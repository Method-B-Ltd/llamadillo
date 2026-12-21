import grp
import os
import re
import shlex
import stat
import subprocess
import sys

from .const import (
    APPARMOR_PROFILES,
    CONF,
    DEFAULT_GROUPS,
    EX_OK,
    EX_PROBLEMS,
    EX_USAGE,
    GGML_CUDA,
    GGML_VULKAN,
    HOME_DIR,
    MODELS_INI,
    NVIDIA_UVM,
    PROG,
    SERVER,
    SERVICE_USER,
    SOCK,
    STORE,
    STORE_MODE,
    UNIT,
    VULKAN_ICD_DIRS,
    XDG_CACHE,
)
from .output import die, row, warn
from .service import discovery_enabled, fetch_models, read_conf, systemd_props
from .store import Problem, service_ids, store_gguf_files, store_problems

DEVICE_LINE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*\d:\s+\S")
CUDA_SO_MAJOR = re.compile(r"^lib(?:cudart|cublas)\.so\.(\d+)")


def service_group_gids(gid, props):
    names = (props.get("SupplementaryGroups") or "").split() or list(DEFAULT_GROUPS)
    gids = [gid]
    for name in names:
        try:
            gids.append(grp.getgrnam(name).gr_gid)
        except KeyError:
            continue
    return sorted(set(gids))


def service_env(props):
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
    raw = props.get("Environment") or ""
    try:
        items = shlex.split(raw)
    except ValueError:
        items = raw.split()
    for it in items:
        k, sep, v = it.partition("=")
        if sep and k:
            env[k] = v
    env.setdefault("HOME", HOME_DIR)
    env.setdefault("XDG_CACHE_HOME", XDG_CACHE)
    return env


def list_devices_as_service(uid, gid, props):
    """Run llama-server --list-devices as the service user. Returns (text, ok) or None."""
    if not os.path.exists(SERVER) or os.geteuid() != 0:
        return None
    try:
        p = subprocess.run(
            [SERVER, "--list-devices"],
            capture_output=True, text=True, timeout=120,
            user=uid, group=gid, extra_groups=service_group_gids(gid, props),
            cwd="/", env=service_env(props),
        )
    except Exception as e:
        return (f"could not run {SERVER} as {SERVICE_USER}: {e}", False)
    if p.returncode != 0:
        return (f"{os.path.basename(SERVER)} exited {p.returncode}", False)

    text = (p.stdout or "") + (p.stderr or "")
    seen_header = False
    devices = []
    for ln in (s.strip() for s in text.splitlines() if s.strip()):
        if ln.lower().startswith("available devices"):
            seen_header, devices = True, []
            continue
        if not seen_header:
            continue
        if ln.startswith("(none)"):
            devices = []
            break
        if DEVICE_LINE.match(ln):
            devices.append(ln)
    if not devices:
        return ("(none) - no GPU backend loaded", False)
    return ("; ".join(devices), True)


def backend_problems():
    """Check backend prerequisites outside package Depends:."""
    problems = []

    if os.path.exists(GGML_VULKAN):
        icds = []
        for d in VULKAN_ICD_DIRS:
            try:
                icds.extend(n for n in os.listdir(d) if n.endswith(".json"))
            except OSError:
                continue
        if not icds:
            problems.append(
                Problem(
                    "no vulkan driver",
                    f"no ICD manifest in {' or '.join(VULKAN_ICD_DIRS)}",
                    manual="llama-server will fall back to CPU.\n"
                    "  AMD/Intel: sudo apt install mesa-vulkan-drivers\n"
                    "  NVIDIA:    install llamadillo-cuda instead",
                )
            )

    if not os.path.exists(GGML_CUDA):
        return problems

    try:
        out = subprocess.run(
            ["ldd", GGML_CUDA], capture_output=True, text=True, timeout=30,
        ).stdout
    except Exception:
        out = ""
    missing = [
        ln.split("=>")[0].strip()
        for ln in out.splitlines()
        if ln.strip().endswith("=> not found")
    ]
    if missing:
        majors = {
            m.group(1) for lib in missing if (m := CUDA_SO_MAJOR.match(lib))
        }
        ver = f"{sorted(majors)[0]}-*" if len(majors) == 1 else "<major>-*"
        problems.append(
            Problem(
                "cuda libraries missing",
                ", ".join(missing),
                manual="llama-server will still start and fall back to CPU.\n"
                f"Install the matching NVIDIA driver and CUDA runtime (e.g. cuda-cudart-{ver}, libcublas-{ver}).",
            )
        )

    if not os.path.exists(NVIDIA_UVM):
        problems.append(
            Problem(
                "nvidia-uvm absent",
                f"{NVIDIA_UVM} does not exist",
                manual="The service profile denies nvidia-modprobe, so create it beforehand:\n"
                "  now:       sudo modprobe nvidia_uvm\n"
                "  at boot:   sudo systemctl enable --now nvidia-persistenced",
            )
        )

    return problems


def denials_since_boot():
    """Return (total, recent_hits) for AppArmor denials this boot, or None if unreadable."""
    try:
        p = subprocess.run(
            ["journalctl", "-k", "-b", "--no-pager", "-n", "2000"],
            capture_output=True, text=True, timeout=30,
        )
    except Exception:
        return None
    if p.returncode != 0:
        return None
    hits = [
        line.strip()
        for line in p.stdout.splitlines()
        if 'apparmor="DENIED"' in line and 'profile="llamadillo' in line
    ]
    return len(hits), hits[-5:]


def apparmor_loaded():
    modes = {}
    try:
        with open(APPARMOR_PROFILES) as fh:
            for line in fh:
                name, _, mode = line.strip().rpartition(" ")
                if name.startswith("llamadillo"):
                    modes[name] = mode.strip("()")
    except OSError:
        return None
    return modes


def cmd_doctor(args):
    if args.preflight:
        problems = backend_problems()
        for p in problems:
            print(f"warning: {p.what}", file=sys.stderr)
            for line in f"{p.detail}\n{p.manual or ''}".rstrip().splitlines():
                print(f"  {line}", file=sys.stderr)
        return EX_PROBLEMS if problems else EX_OK

    uid, gid = service_ids()
    conf = read_conf()
    discovery = discovery_enabled(conf)

    interactive = (
        not args.check
        and not args.fix
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )
    check_only = args.check or (not args.fix and not interactive)

    problems = []
    skipped = []

    print("== identity ==")
    row("user/group", f"{SERVICE_USER} (uid {uid}, gid {gid})")

    print("== service ==")
    props = systemd_props(
        "LoadState", "ActiveState", "SubState", "UnitFileState",
        "ExecMainStatus", "NRestarts", "SupplementaryGroups", "Environment",
    )
    if not props or props.get("LoadState") != "loaded":
        row("unit", f"not loaded ({props.get('LoadState', 'unknown')})")
        problems.append(
            Problem(
                "unit not loaded",
                f"systemctl could not load {UNIT}",
                manual=f"systemctl status {UNIT}",
            )
        )
    else:
        row(
            "unit",
            f"{props.get('ActiveState')} / {props.get('SubState')} "
            f"({props.get('UnitFileState')})",
        )
        row(
            "exit status",
            f"{props.get('ExecMainStatus')}, restarts {props.get('NRestarts')}",
        )
        if props.get("ActiveState") not in ("active", "activating"):
            problems.append(
                Problem(
                    "service not running",
                    f"ActiveState={props.get('ActiveState')}",
                    manual=f"sudo systemctl start {UNIT}\njournalctl -u {UNIT} -n 50",
                )
            )

    if os.path.exists(SOCK):
        sst = os.stat(SOCK)
        row("socket", f"{SOCK} ({sst.st_uid}:{sst.st_gid} {stat.S_IMODE(sst.st_mode):04o})")
    else:
        row("socket", f"absent at {SOCK}")

    print("== confinement ==")
    modes = apparmor_loaded()
    if modes is None:
        row("apparmor", f"cannot read {APPARMOR_PROFILES} (needs root)")
        skipped.append("loaded AppArmor profiles")
    elif not modes:
        row("apparmor", "no llamadillo profiles loaded")
        problems.append(
            Problem(
                "profiles not loaded",
                "the kernel has no llamadillo profile",
                manual="sudo apparmor_parser -r /etc/apparmor.d/llamadillo",
            )
        )
    else:
        for name in sorted(modes):
            row("apparmor", f"{name:<20} {modes[name]}")

    denials = denials_since_boot()
    if denials is None:
        row("denials", "cannot read kernel journal (needs root or systemd-journal)")
        skipped.append("AppArmor denials since boot")
    else:
        n_denials, hits = denials
        if hits:
            row("denials", f"{n_denials} this boot, most recent:")
            for h in hits[-3:]:
                print(f"      {h[-160:]}")
            problems.append(
                Problem("apparmor denials", f"{n_denials} denial(s) for llamadillo profiles")
            )
        elif modes:
            row("denials", "none this boot")

    print("== gpu ==")
    dev = list_devices_as_service(uid, gid, props)
    if dev is None:
        if not os.path.exists(SERVER):
            row("devices", f"no backend installed ({SERVER} absent)")
            problems.append(
                Problem(
                    "no backend package",
                    f"{SERVER} does not exist",
                    manual="sudo apt install llamadillo-cuda    # NVIDIA\n"
                    "sudo apt install llamadillo-vulkan  # AMD/Intel (Mesa)",
                )
            )
        else:
            row("devices", f"not checked (needs root to run as {SERVICE_USER})")
            skipped.append("GPU visibility as service user")
    else:
        text, ok = dev
        row("devices", text)
        if not ok:
            problems.append(Problem("no GPU visible to the service", text))

    problems.extend(backend_problems())

    print("== model store ==")
    if os.geteuid() != 0:
        row("store", f"not checked (needs root; store is mode {STORE_MODE:04o})")
        skipped.append("model store ownership and readability")
    else:
        sp = store_problems(uid, gid)
        files = store_gguf_files()
        row("store", f"{STORE} ({len(files)} .gguf)")
        row("discovery", f"{'on' if discovery else 'off'} (LLAMA_ARG_MODELS_DIR in {CONF})")
        if not sp:
            row("permissions", f"all models readable by {SERVICE_USER}")
        problems.extend(sp)

    print("== served ==")
    data = fetch_models(args.socket, args.url, conf=conf, soft=True)
    if data is None:
        row("models", "service unreachable")
        skipped.append("served models")
    else:
        models = data.get("data") or []
        if not models:
            row("models", "none served")
            if discovery:
                n = len(store_gguf_files()) if os.geteuid() == 0 else -1
                if n == 0:
                    problems.append(
                        Problem(
                            "no models in the store",
                            f"{STORE} is empty",
                            manual=f"sudo {PROG} import Model.gguf",
                        )
                    )
                else:
                    problems.append(
                        Problem(
                            "no models served",
                            f"{STORE} has {n} .gguf file(s) but none are served"
                            if n > 0 else "server reports no models",
                            manual=f"sudo systemctl restart {UNIT}",
                        )
                    )
            else:
                problems.append(
                    Problem(
                        "no models served",
                        f"discovery is off and {MODELS_INI} defines none",
                        manual=f"Add a section to {MODELS_INI} or set LLAMA_ARG_MODELS_DIR in {CONF}.",
                    )
                )
        else:
            for m in models:
                print(f"  {m.get('id', '?'):<28} {m.get('source', '?')}")

    print()
    if skipped:
        print(f"INCOMPLETE: {len(skipped)} check(s) skipped:")
        for item in skipped:
            print(f"  - {item}")
        print()
        if not problems:
            print(f"Re-run with root: sudo {PROG} doctor{' --check' if args.check else ''}")
            return EX_USAGE

    if not problems:
        print("No problems found.")
        return EX_OK

    fixable = [p for p in problems if p.fix]
    print(f"{len(problems)} problem(s) found ({len(fixable)} fixable):")
    print()
    for p in problems:
        print(f"  [{'fixable' if p.fix else 'report '}] {p.what}")
        for line in p.detail.splitlines():
            print(f"      {line}")
        if p.manual:
            for line in p.manual.splitlines():
                print(f"      {line}")
        print()

    if check_only:
        return EX_PROBLEMS

    if not fixable:
        return EX_PROBLEMS

    if os.geteuid() != 0:
        die("fixing requires root", EX_USAGE, f"  sudo {PROG} doctor --fix")

    done = 0
    for p in fixable:
        if interactive:
            try:
                ans = input(f"Fix {p.what}? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if ans not in ("y", "yes"):
                continue
        try:
            p.fix()
            print(f"  fixed: {p.what}")
            done += 1
        except OSError as e:
            warn(f"could not fix {p.what}: {e}")

    remaining = store_problems(uid, gid)
    unfixable = [p for p in problems if not p.fix]
    print()
    print(f"Applied {done} fix(es).")
    if remaining:
        print(f"{len(remaining)} store problem(s) remain.")
        return EX_PROBLEMS
    if done:
        print(f"Restart to re-run discovery: sudo systemctl restart {UNIT}")
    return EX_PROBLEMS if unfixable else EX_OK
