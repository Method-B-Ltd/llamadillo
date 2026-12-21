import os
import shutil

from .const import (
    EX_OK,
    EX_PROBLEMS,
    EX_USAGE,
    GGUF_MAGIC,
    MODEL_MODE,
    PROG,
    SERVICE_USER,
    STORE,
)
from .output import die, warn
from .store import readable_as, service_ids


def cmd_import(args):
    if os.geteuid() != 0:
        die("import requires root", EX_USAGE)
    uid, gid = service_ids()

    try:
        store_dev = os.stat(STORE).st_dev
    except OSError as e:
        die(f"no model store at {STORE}: {e.strerror}", EX_USAGE)

    rc = EX_OK
    for src in args.files:
        name = os.path.basename(src)
        dst = os.path.join(STORE, name)

        if not os.path.isfile(src):
            warn(f"{src}: not a regular file")
            rc = EX_PROBLEMS
            continue

        same_file = os.path.exists(dst) and os.path.samefile(src, dst)
        if os.path.exists(dst) and not args.force:
            warn(f"{name} already in the store (use --force to replace)")
            rc = EX_PROBLEMS
            continue

        try:
            with open(src, "rb") as fh:
                magic = fh.read(4)
        except OSError as e:
            warn(f"{src}: {e.strerror}")
            rc = EX_PROBLEMS
            continue
        if magic != GGUF_MAGIC and not args.force:
            warn(f"{name}: missing GGUF magic ({magic!r}); use --force to import anyway")
            rc = EX_PROBLEMS
            continue

        if not name.endswith(".gguf"):
            warn(f"{name}: filename does not end in .gguf; discovery ignores non-.gguf files")

        try:
            if same_file:
                os.chown(dst, 0, gid)
                os.chmod(dst, MODEL_MODE)
                how = "updated in place"
            else:
                same_fs = os.stat(src).st_dev == store_dev
                copying = args.keep or not same_fs

                if copying:
                    need = os.path.getsize(src)
                    free = shutil.disk_usage(STORE).free
                    if need > free and not args.force:
                        warn(
                            f"{name} needs {need / 2**30:.1f} GiB; "
                            f"{STORE} has {free / 2**30:.1f} GiB free (--force to ignore)"
                        )
                        rc = EX_PROBLEMS
                        continue

                    tmp = f"{dst}.llamadillo-partial"
                    try:
                        shutil.copyfile(src, tmp)
                        os.chown(tmp, 0, gid)
                        os.chmod(tmp, MODEL_MODE)
                        os.replace(tmp, dst)
                    except BaseException:
                        try:
                            os.unlink(tmp)
                        except OSError:
                            pass
                        raise
                    if not args.keep:
                        os.unlink(src)
                    how = "copied" if args.keep else "copied across filesystems"
                else:
                    # rename preserves source uid/gid and ignores setgid
                    os.rename(src, dst)
                    os.chown(dst, 0, gid)
                    os.chmod(dst, MODEL_MODE)
                    how = "moved"
        except OSError as e:
            warn(f"{name}: {e.strerror or e}")
            rc = EX_PROBLEMS
            continue

        denied = readable_as(uid, gid, dst)
        if denied:
            warn(f"{name}: {SERVICE_USER} cannot read it ({os.strerror(denied)})")
            print(f"  run: sudo {PROG} doctor --fix")
            rc = EX_PROBLEMS
            continue

        print(f"{how} {src} -> {dst} (root:{SERVICE_USER} {MODEL_MODE:04o})")

    return rc
