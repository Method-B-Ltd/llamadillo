#!/usr/bin/env python3
"""Build Debian packages for llamadillo from upstream llama.cpp GitHub releases."""

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
STAGE = ROOT / "stage"
CACHE = ROOT / "cache"
PKG = "llamadillo"
MAINTAINER = "Michael Mulqueen <mike@method-b.uk>"
REPO = "ggml-org/llama.cpp"
API_BASE = f"https://api.github.com/repos/{REPO}/releases"
DL_BASE = f"https://github.com/{REPO}/releases/download"

ARCH_INFIX = {"amd64": "x64", "arm64": "arm64"}
BACKENDS = ("vulkan", "cuda")
RELEASE_RE = re.compile(r"^v\d+\.\d+\.\d+$")
NIGHTLY_RE = re.compile(r"^b\d+$")
OUT_OF_BAND_RE = re.compile(
    r"^(libcuda|libcudart|libcublas|libcublasLt|libnvidia-ml|libnvcuvid|libnvrtc|libnvidia-[a-z-]+)\.so"
)
# Vendored upstream licence notices reflected in debian/copyright.
UPSTREAM_LICENSES = frozenset({"llama.cpp", "Wuffs", "cpp-httplib", "jsonhpp", "shaderc"})


def die(msg):
    sys.exit(f"error: {msg}")


def run(cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def default_arch():
    env = os.environ.get("DEB_HOST_ARCH")
    if env:
        return env
    return subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()


def arch_infix(arch):
    if arch not in ARCH_INFIX:
        die(f"unsupported dpkg arch {arch!r}")
    return ARCH_INFIX[arch]


def read_version():
    vals = {}
    for line in (ROOT / "VERSION").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        vals[k.strip()] = v.strip()
    pin = vals.get("LLAMA_VERSION") or die("LLAMA_VERSION missing in VERSION")
    rev = os.environ.get("DEB_REVISION") or vals.get("DEB_REVISION") or "1"
    return pin, rev


def http_request(url):
    headers = {"User-Agent": f"{PKG}-build"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def fetch_json(url):
    with urllib.request.urlopen(http_request(url), timeout=30) as resp:
        return json.load(resp)


def download_file(url, dest):
    dest = Path(dest)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".dl-")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with urllib.request.urlopen(http_request(url), timeout=300) as resp, tmp.open("wb") as out:
            shutil.copyfileobj(resp, out, 1024 * 1024)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_releases(max_pages=3):
    for page in range(1, max_pages + 1):
        items = fetch_json(f"{API_BASE}?per_page=100&page={page}")
        if not items:
            break
        yield from items


def digest_of(meta, name):
    asset = next((a for a in meta.get("assets", []) if a["name"] == name), None)
    if asset is None:
        die(f"{name} not found in release {meta.get('tag_name')}")
    dg = asset.get("digest") or ""
    if not dg.startswith("sha256:"):
        die(f"{name} has no sha256 digest")
    return dg.split(":", 1)[1]


def release_meta(build):
    p = CACHE / build / "asset.json"
    if not p.is_file() or p.stat().st_size == 0:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(fetch_json(f"{API_BASE}/tags/{build}"), indent=2))
    return json.loads(p.read_text())


def resolve_pin(pin):
    if not (RELEASE_RE.match(pin) or NIGHTLY_RE.match(pin)):
        die(f"unrecognised tag {pin!r}: expected v<x.y.z> or b<N>")

    pindir = CACHE / pin
    resolved = pindir / "resolved"
    if resolved.is_file() and resolved.stat().st_size > 0:
        tag = resolved.read_text().strip().removeprefix("BUILD_TAG=")
        if NIGHTLY_RE.match(tag):
            return tag

    pindir.mkdir(parents=True, exist_ok=True)
    if NIGHTLY_RE.match(pin):
        build = pin
    else:
        rel_path = pindir / "release.json"
        if not rel_path.is_file() or rel_path.stat().st_size == 0:
            rel_path.write_text(json.dumps(fetch_json(f"{API_BASE}/tags/{pin}"), indent=2))
        rel = json.loads(rel_path.read_text())
        want = digest_of(rel, "nightly-tag.txt")
        ptr = pindir / "nightly-tag.txt"
        if not ptr.is_file() or sha256_file(ptr) != want:
            download_file(f"{DL_BASE}/{pin}/nightly-tag.txt", ptr)
            if sha256_file(ptr) != want:
                ptr.unlink(missing_ok=True)
                die("nightly-tag.txt digest mismatch")
        build = ptr.read_text().strip()
        if not NIGHTLY_RE.match(build):
            die(f"nightly-tag.txt does not name a nightly: {build!r}")

    resolved.write_text(f"{build}\n")
    return build


def asset_name(backend, arch, build, cuda_series=""):
    infix = arch_infix(arch)
    names = sorted(a["name"] for a in release_meta(build)["assets"])

    if backend == "vulkan":
        want = f"llama-{build}-bin-ubuntu-vulkan-{infix}.tar.gz"
        if want not in names:
            die(f"{build} has no Vulkan asset for {infix}")
        return want

    if backend == "cuda":
        pat = re.compile(rf"^llama-{re.escape(build)}-bin-ubuntu-cuda-(\d+)\.(\d+)-{infix}\.tar\.gz$")
        found = []
        for n in names:
            m = pat.match(n)
            if m:
                found.append((int(m.group(1)), int(m.group(2)), n))
        if not found:
            die(f"{build} has no Linux CUDA asset for {infix}")
        if cuda_series:
            matches = [f for f in found if f"{f[0]}.{f[1]}" == cuda_series]
            if not matches:
                have = ", ".join(f"{a}.{b}" for a, b, _ in sorted(found))
                die(f"CUDA_SERIES={cuda_series} not published for {infix} at {build} (have: {have})")
            return matches[0][2]
        return max(found)[2]

    die(f"unknown backend {backend!r}")


def fetch_tree(pin, backend, arch, cuda_series=""):
    build = resolve_pin(pin)
    if pin != build:
        print(f"==> {pin} -> {build}", file=sys.stderr)

    asset = asset_name(backend, arch, build, cuda_series)
    want = digest_of(release_meta(build), asset)

    bdir = CACHE / build
    tarball = bdir / asset
    if tarball.is_file() and sha256_file(tarball) == want:
        print(f"==> cached {asset} (digest ok)", file=sys.stderr)
    else:
        print(f"==> downloading {asset}", file=sys.stderr)
        download_file(f"{DL_BASE}/{build}/{asset}", tarball)
        got = sha256_file(tarball)
        if got != want:
            tarball.unlink(missing_ok=True)
            die(f"digest mismatch for {asset}: got {got}, want {want}")

    tree = bdir / asset.removesuffix(".tar.gz")
    if not (tree / "llama-server").is_file():
        if tree.exists():
            shutil.rmtree(tree)
        tmp = Path(tempfile.mkdtemp(dir=bdir, prefix=".unpack-"))
        try:
            with tarfile.open(tarball, "r:gz") as tf:
                tf.extractall(tmp)
            dirs = [p for p in tmp.iterdir() if p.is_dir()]
            if len(dirs) != 1 or not (dirs[0] / "llama-server").is_file():
                die(f"unexpected archive layout in {asset}")
            dirs[0].rename(tree)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        print(f"==> unpacked {tree.name}", file=sys.stderr)

    return tree, build, asset


def upstream_series(tree):
    pat = re.compile(r"^libllama\.so\.(\d+\.\d+\.\d+)$")
    versions = []
    for p in Path(tree).iterdir():
        m = pat.match(p.name)
        if m:
            versions.append((tuple(int(x) for x in m.group(1).split(".")), m.group(1)))
    if not versions:
        die(f"no libllama.so.<x.y.z> in {tree}")
    return max(versions)[1]


def deb_version(pin, rev, build, tree=None):
    if RELEASE_RE.match(pin):
        if tree is not None:
            series = upstream_series(tree)
            if series != pin[1:]:
                die(f"{pin} resolves to {build}, whose libllama reports {series}")
        return f"{pin[1:]}-{rev}"
    if tree is None:
        die(f"nightly pin {pin} needs an unpacked tarball (run 'just fetch {pin}' or 'just build' first)")
    return f"{upstream_series(tree)}+{build}-{rev}"


def elf_arch(binary):
    out = subprocess.check_output(["readelf", "-h", str(binary)], text=True)
    for line in out.splitlines():
        if line.strip().startswith("Machine:"):
            if "X86-64" in line:
                return "amd64"
            if "AArch64" in line:
                return "arm64"
            die(f"unknown ELF machine in {binary}: {line.strip()}")
    die(f"could not read ELF header of {binary}")


def check_interface(tree):
    """Verify LLAMA_ARG_* keys and ExecStart flags exist in the upstream binaries."""
    names = set()
    conf = (ROOT / "config/server.conf").read_text()
    names.update(re.findall(r"^(LLAMA_ARG_[A-Z0-9_]+)", conf, flags=re.M))
    for path in list((ROOT / "systemd").glob("*.service")) + list((ROOT / "systemd").glob("dropin-*.conf")):
        for line in path.read_text().splitlines():
            if line.startswith("ExecStart="):
                names.update(re.findall(r"--[a-z][a-z0-9-]+", line))
    if not names:
        die("found no interface names to verify")

    targets = [tree / "llama-server", *sorted(tree.glob("libllama*.so*"))]
    if len(targets) < 2:
        die(f"no libllama* found in {tree}")
    haystack = subprocess.check_output(["strings", "--", *(str(p) for p in targets)], text=True, errors="ignore")
    missing = sorted(n for n in names if n not in haystack)
    if missing:
        die("upstream build is missing expected interface names: " + ", ".join(missing))


def check_licenses(tree):
    """Verify upstream's embedded 'License for ...' notices match debian/copyright."""
    targets = [tree / "llama", *sorted(tree.glob("libllama*.so*"))]
    if len(targets) < 2:
        die(f"no libllama* found in {tree}")
    out = subprocess.check_output(["strings", "--", *(str(p) for p in targets)], text=True, errors="ignore")
    found = set(re.findall(r"^License for (.+)$", out, flags=re.M))
    if not found:
        die("found no 'License for ...' notices in upstream binaries")
    added = sorted(found - UPSTREAM_LICENSES)
    removed = sorted(UPSTREAM_LICENSES - found)
    if added or removed:
        parts = []
        if added:
            parts.append("added: " + ", ".join(added))
        if removed:
            parts.append("removed: " + ", ".join(removed))
        die(
            "upstream vendored licences changed (" + "; ".join(parts)
            + "); review and update debian/copyright and UPSTREAM_LICENSES"
        )


def shlibdeps(stage, arch, backend):
    libdir = stage / "usr/lib/llamadillo"
    all_entries = {p.name for p in libdir.iterdir()}
    files = sorted(p for p in libdir.iterdir() if p.is_file() and not p.is_symlink())

    need = {}
    for f in files:
        out = subprocess.check_output(["objdump", "-p", str(f)], text=True)
        need[f] = {ln.split()[1] for ln in out.splitlines() if " NEEDED " in ln}

    withheld = [f for f in files if any(OUT_OF_BAND_RE.match(n) for n in need[f])]
    analysed = [f for f in files if f not in withheld]
    if not analysed:
        die("every staged binary requires an out-of-band library")

    covered = set().union(*(need[f] for f in analysed)) | all_entries
    lost = sorted(
        n for f in withheld for n in need[f]
        if n not in covered and not OUT_OF_BAND_RE.match(n)
    )
    if lost:
        die("withholding out-of-band modules would drop dependencies: " + ", ".join(lost))

    for f in withheld:
        libs = " ".join(sorted(n for n in need[f] if OUT_OF_BAND_RE.match(n)))
        print(f"==> withheld {f.name} ({libs})", file=sys.stderr)

    with tempfile.TemporaryDirectory() as work:
        w = Path(work)
        (w / "debian").mkdir()
        (w / "debian/control").write_text(
            f"Source: {PKG}\n\nPackage: {PKG}-{backend}\nArchitecture: {arch}\n"
        )
        env = dict(os.environ, DEB_HOST_ARCH=arch)
        p = subprocess.run(
            ["dpkg-shlibdeps", "-O", f"-l{libdir}", *(str(f) for f in analysed)],
            cwd=w, env=env, capture_output=True, text=True,
        )
        for line in p.stderr.splitlines():
            if "cannot extract name and version" in line or "diversions involved" in line:
                continue
            if "warning" in line or "error" in line:
                print(line, file=sys.stderr)
        if p.returncode != 0:
            die(f"dpkg-shlibdeps failed for {arch} (exit {p.returncode})")
        deps = ""
        for line in p.stdout.splitlines():
            if line.startswith("shlibs:Depends="):
                deps = line.removeprefix("shlibs:Depends=").strip()
        if not deps:
            die("dpkg-shlibdeps produced empty Depends")
        return deps


def cuda_major(asset):
    m = re.search(r"-cuda-(\d+)\.\d+", asset)
    if not m:
        die(f"no CUDA version in {asset!r}")
    return m.group(1)


def backend_metadata(backend, arch, asset):
    if backend == "vulkan":
        return (
            "cuda",
            "misc",
            "mesa-vulkan-drivers | vulkan-icd",
            "vulkan-tools",
            f"Vulkan build for {arch}",
        )
    major = cuda_major(asset)
    ver = re.search(r"-cuda-([0-9.]+)-", asset).group(1)
    runtime = f"cuda-cudart-{major}-1 | libcudart.so.{major}, libcublas-{major}-1 | libcublas.so.{major}"
    drivers = {
        "13": "nvidia-driver-580 | cuda-drivers | libcuda.so.1",
        "12": "nvidia-driver-570 | nvidia-driver-580 | cuda-drivers | libcuda.so.1",
    }
    driver = drivers.get(major, "cuda-drivers | libcuda.so.1")
    return ("vulkan", "contrib/misc", "", f"{driver}, {runtime}, nvidia-smi", f"CUDA {ver} build for {arch}")


def install_file(src, dst, mode):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    dst.chmod(mode)


def gzip_bytes(data):
    return gzip.compress(data, compresslevel=9, mtime=0)


def write_doc_and_overrides(stage, pkg_name, deb_ver, pin, build, override_tmpl):
    doc = stage / "usr/share/doc" / pkg_name
    doc.mkdir(parents=True, exist_ok=True)
    install_file(ROOT / "debian/copyright", doc / "copyright", 0o644)

    upstream = build if pin == build else f"{pin} ({build})"
    changelog = (
        f"{pkg_name} ({deb_ver}) unstable; urgency=medium\n\n"
        f"  * Package upstream llama.cpp {upstream}.\n\n"
        f" -- {MAINTAINER}  {datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S +0000')}\n"
    ).encode()
    cl_path = doc / "changelog.Debian.gz"
    cl_path.write_bytes(gzip_bytes(changelog))
    cl_path.chmod(0o644)

    ov_dir = stage / "usr/share/lintian/overrides"
    ov_dir.mkdir(parents=True, exist_ok=True)
    ov = ov_dir / pkg_name
    ov.write_text((ROOT / override_tmpl).read_text().replace("@PKG@", pkg_name))
    ov.chmod(0o644)


def render_control(template, values):
    lines = [l for l in (ROOT / template).read_text().splitlines(keepends=True) if not l.startswith("#")]
    text = "".join(lines)
    missing = sorted(k for k in set(re.findall(r"@([A-Z_]+)@", text)) if k not in values)
    if missing:
        die(f"missing control placeholder(s) for {template}: {', '.join(missing)}")
    text = re.sub(r"@([A-Z_]+)@", lambda m: str(values[m.group(1)]), text)
    return re.sub(r"^[A-Za-z][A-Za-z0-9-]*:[ \t]*$\n", "", text, flags=re.M)


def write_md5sums(stage):
    conffiles = set()
    cf = stage / "DEBIAN/conffiles"
    if cf.is_file():
        conffiles = {ln.strip().lstrip("/") for ln in cf.read_text().splitlines() if ln.strip()}

    entries = []
    for p in sorted(stage.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(stage).as_posix()
        if rel.startswith("DEBIAN/") or rel in conffiles:
            continue
        h = hashlib.md5(p.read_bytes()).hexdigest()
        entries.append(f"{h}  {rel}\n")
    out = stage / "DEBIAN/md5sums"
    out.write_text("".join(entries))
    out.chmod(0o644)


def finish_deb(stage, deb_name, control_tmpl, values):
    size = subprocess.check_output(
        ["du", "-sk", "--exclude=DEBIAN", str(stage)], text=True
    ).split()[0]
    values = dict(values, INSTALLED_SIZE=size)
    ctrl = stage / "DEBIAN/control"
    ctrl.write_text(render_control(control_tmpl, values))
    ctrl.chmod(0o644)
    write_md5sums(stage)

    deb = ROOT / deb_name
    run(["dpkg-deb", "--root-owner-group", "-Zzstd", "-z3", "--build", str(stage), str(deb)],
        stdout=subprocess.DEVNULL)
    human = subprocess.check_output(["du", "-h", str(deb)], text=True).split()[0]
    print(f"==> built {deb_name} ({human})")


def build_common(pin, rev):
    build = resolve_pin(pin)
    tree = None
    bdir = CACHE / build
    if bdir.is_dir():
        trees = sorted(p for p in bdir.iterdir() if p.is_dir() and p.name.startswith("llama-"))
        if trees:
            tree = trees[0]
    deb_ver = deb_version(pin, rev, build, tree)

    stage = STAGE / "common"
    deb_name = f"{PKG}_{deb_ver}_all.deb"
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "DEBIAN").mkdir(parents=True)

    install_file(ROOT / "systemd/llamadillo.service", stage / "usr/lib/systemd/system/llamadillo.service", 0o644)
    install_file(ROOT / "config/server.conf", stage / "etc/llamadillo/server.conf", 0o644)
    install_file(ROOT / "config/models.ini", stage / "etc/llamadillo/models.ini", 0o644)
    install_file(ROOT / "apparmor/llamadillo", stage / "etc/apparmor.d/llamadillo", 0o644)
    install_file(ROOT / "apparmor/usr.lib.llamadillo.llama", stage / "etc/apparmor.d/usr.lib.llamadillo.llama", 0o644)

    install_file(ROOT / "tools/bin/llamadillo", stage / "usr/bin/llamadillo", 0o755)
    for py in sorted((ROOT / "tools/llamadillo").glob("*.py")):
        install_file(py, stage / "usr/share/llamadillo/llamadillo" / py.name, 0o644)

    for section, name in (("man1", "llamadillo.1"), ("man8", "llamadillo.service.8")):
        dst = stage / "usr/share/man" / section / f"{name}.gz"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(gzip_bytes((ROOT / "debian" / name).read_bytes()))
        dst.chmod(0o644)

    write_doc_and_overrides(stage, PKG, deb_ver, pin, build, "debian/lintian-overrides.common.in")

    install_file(ROOT / "debian/common.conffiles", stage / "DEBIAN/conffiles", 0o644)
    install_file(ROOT / "debian/common.postinst", stage / "DEBIAN/postinst", 0o755)
    install_file(ROOT / "debian/common.postrm", stage / "DEBIAN/postrm", 0o755)

    finish_deb(stage, deb_name, "debian/control-common.in", {"DEB_VERSION": deb_ver})


def build_backend(backend, pin, rev, arch, cuda_series=""):
    if backend not in BACKENDS:
        die(f"unknown backend {backend!r} (expected vulkan or cuda)")

    src, build, asset = fetch_tree(pin, backend, arch, cuda_series)
    got_arch = elf_arch(src / "llama-server")
    if got_arch != arch:
        die(f"{asset} contains {got_arch} binaries, expected {arch}")
    check_interface(src)
    check_licenses(src)
    deb_ver = deb_version(pin, rev, build, src)

    pkg_name = f"{PKG}-{backend}"
    stage = STAGE / f"{backend}-{arch}"
    deb_name = f"{pkg_name}_{deb_ver}_{arch}.deb"
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "DEBIAN").mkdir(parents=True)

    libdir = stage / "usr/lib/llamadillo"
    libdir.mkdir(parents=True)
    for exe in ("llama", "llama-server", "llama-quantize"):
        install_file(src / exe, libdir / exe, 0o755)
    for so in sorted(src.glob("*.so*")):
        if OUT_OF_BAND_RE.match(so.name):
            die(f"upstream archive unexpectedly bundles out-of-band library {so.name}")
        dst = libdir / so.name
        if so.is_symlink():
            os.symlink(os.readlink(so), dst)
        else:
            install_file(so, dst, 0o644)

    install_file(
        ROOT / f"systemd/dropin-{backend}.conf",
        stage / "usr/lib/systemd/system/llamadillo.service.d/10-backend.conf",
        0o644,
    )
    install_file(
        ROOT / f"apparmor/backend-{backend}",
        stage / "etc/apparmor.d/llamadillo.d/backend",
        0o644,
    )

    write_doc_and_overrides(stage, pkg_name, deb_ver, pin, build, "debian/lintian-overrides.backend.in")

    install_file(ROOT / "debian/backend.postinst", stage / "DEBIAN/postinst", 0o755)
    install_file(ROOT / "debian/backend.prerm", stage / "DEBIAN/prerm", 0o755)
    install_file(ROOT / "debian/backend.postrm", stage / "DEBIAN/postrm", 0o755)

    depends = shlibdeps(stage, arch, backend)
    other, section, recommends, suggests, bdesc = backend_metadata(backend, arch, asset)
    finish_deb(
        stage,
        deb_name,
        "debian/control-backend.in",
        {
            "DEB_VERSION": deb_ver,
            "LLAMA_VERSION": pin,
            "LLAMA_BUILD": build,
            "ARCH": arch,
            "SECTION": section,
            "BACKEND": backend,
            "BACKEND_OTHER": other,
            "BACKEND_DESC": bdesc,
            "DEPENDS": depends,
            "RECOMMENDS": recommends,
            "SUGGESTS": suggests,
        },
    )


def find_latest_release():
    for r in iter_releases():
        if RELEASE_RE.match(r["tag_name"]):
            return r["tag_name"]
    die("no v<x.y.z> release found in recent tags")


def find_latest_nightly(arch):
    infix = arch_infix(arch)
    for r in iter_releases():
        tag = r["tag_name"]
        if not NIGHTLY_RE.match(tag):
            continue
        names = {a["name"] for a in r["assets"]}
        if f"llama-{tag}-bin-ubuntu-vulkan-{infix}.tar.gz" not in names:
            continue
        if any(re.fullmatch(rf"llama-{tag}-bin-ubuntu-cuda-[0-9.]+-{infix}\.tar\.gz", n) for n in names):
            return tag
    die(f"no recent nightly carries both backends for {infix}")


def cmd_latest(_args):
    print(find_latest_release())


def cmd_nightlies(args):
    print(find_latest_nightly(args.arch))


def cmd_releases(_args):
    count = 0
    for r in iter_releases(max_pages=1):
        tag = r["tag_name"]
        kind = "release" if RELEASE_RE.match(tag) else "nightly"
        print(f"{tag:<10} {kind:<8} {r['published_at'][:10]}")
        count += 1
        if count >= 40:
            break


def cmd_assets(args):
    pin, _ = read_version()
    pin = args.tag or pin
    build = resolve_pin(pin)
    for a in sorted(release_meta(build)["assets"], key=lambda a: a["name"]):
        if "ubuntu" in a["name"]:
            print(f"  {a['name']:<58} {a['size'] / 1e6:8.1f} MB")


def cmd_bump(args):
    if args.kind == "release":
        tag = find_latest_release()
    elif args.kind == "nightly":
        tag = find_latest_nightly(args.arch)
    else:
        die(f"bump takes 'release' or 'nightly', not {args.kind!r}")
    vf = ROOT / "VERSION"
    text = re.sub(r"^LLAMA_VERSION=.*$", f"LLAMA_VERSION={tag}", vf.read_text(), flags=re.M)
    text = re.sub(r"^DEB_REVISION=.*$", "DEB_REVISION=1", text, flags=re.M)
    vf.write_text(text)
    print(f"VERSION -> {tag}")


def cmd_fetch(args):
    pin, _ = read_version()
    tree, _, _ = fetch_tree(args.tag or pin, args.backend, args.arch, args.cuda_series)
    print(tree)


def cmd_build_common(args):
    pin, rev = read_version()
    build_common(args.tag or pin, rev)


def cmd_build_backend(args):
    pin, rev = read_version()
    build_backend(args.backend, args.tag or pin, rev, args.arch, args.cuda_series)


def cmd_build(args):
    pin, rev = read_version()
    pin = args.tag or pin
    build = resolve_pin(pin)
    print(f"==> building for {args.arch} from {pin} ({build})")
    built = 0
    for b in BACKENDS:
        try:
            asset_name(b, args.arch, build, args.cuda_series)
        except SystemExit:
            print(f"==> skipping {b}: {build} has no {b} asset for {args.arch}")
            continue
        build_backend(b, pin, rev, args.arch, args.cuda_series)
        built += 1
    if not built:
        die(f"no backend could be built for {args.arch}")
    build_common(pin, rev)


def cmd_check(_args):
    debs = sorted(ROOT.glob("*.deb"))
    if not debs:
        die("no .deb files found; run 'just build' first")
    has_lintian = shutil.which("lintian") is not None
    for deb in debs:
        print(f"==> {deb.name}")
        info = subprocess.check_output(["dpkg-deb", "--info", str(deb)], text=True)
        for line in info.splitlines():
            print(f"    {line}")
        print("    --- contents ---")
        contents = subprocess.check_output(["dpkg-deb", "--contents", str(deb)], text=True)
        for line in contents.splitlines():
            cols = line.split()
            if len(cols) >= 6:
                print(f"    {cols[5]} {cols[2]}")
        if has_lintian:
            subprocess.run(["lintian", "--tag-display-limit", "0", str(deb)])
        else:
            print("    (lintian not installed; skipped)")
        print()


def cmd_clean(_args):
    for deb in sorted(ROOT.glob("*.deb")):
        print(f"removing {deb.name}")
        deb.unlink()
    shutil.rmtree(STAGE, ignore_errors=True)


def cmd_distclean(args):
    cmd_clean(args)
    shutil.rmtree(CACHE, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(prog="build.py")
    ap.add_argument("--arch", default=default_arch())
    ap.add_argument("--cuda-series", default=os.environ.get("CUDA_SERIES", ""))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("latest").set_defaults(func=cmd_latest)
    sub.add_parser("nightlies").set_defaults(func=cmd_nightlies)
    sub.add_parser("releases").set_defaults(func=cmd_releases)

    p = sub.add_parser("assets")
    p.add_argument("tag", nargs="?", default="")
    p.set_defaults(func=cmd_assets)

    p = sub.add_parser("bump")
    p.add_argument("kind", nargs="?", default="release")
    p.set_defaults(func=cmd_bump)

    p = sub.add_parser("fetch")
    p.add_argument("tag", nargs="?", default="")
    p.add_argument("backend", nargs="?", default="vulkan")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("build-common")
    p.add_argument("tag", nargs="?", default="")
    p.set_defaults(func=cmd_build_common)

    p = sub.add_parser("build-backend")
    p.add_argument("backend")
    p.add_argument("tag", nargs="?", default="")
    p.set_defaults(func=cmd_build_backend)

    p = sub.add_parser("build")
    p.add_argument("tag", nargs="?", default="")
    p.set_defaults(func=cmd_build)

    sub.add_parser("check").set_defaults(func=cmd_check)
    sub.add_parser("clean").set_defaults(func=cmd_clean)
    sub.add_parser("distclean").set_defaults(func=cmd_distclean)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
