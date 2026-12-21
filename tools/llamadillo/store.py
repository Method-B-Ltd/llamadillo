from dataclasses import dataclass
import errno
import grp
import os
import pwd
import stat
from typing import Callable, Optional

from .const import EX_USAGE, HOME_DIR, MODEL_MODE, SERVICE_USER, STORE, STORE_MODE
from .output import die


@dataclass
class Problem:
    what: str
    detail: str
    fix: Optional[Callable[[], None]] = None
    manual: Optional[str] = None


def service_ids():
    """Return (uid, gid) of the service user, or exit."""
    try:
        pw = pwd.getpwnam(SERVICE_USER)
    except KeyError:
        die(
            f"no {SERVICE_USER} user on this system",
            EX_USAGE,
            "Is llamadillo installed?",
        )
    gid = pw.pw_gid
    try:
        gid = grp.getgrnam(SERVICE_USER).gr_gid
    except KeyError:
        pass
    return pw.pw_uid, gid


def readable_as(uid, gid, path):
    """Open path as uid/gid in a child process to check full path traversal. Returns errno or 0."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        code = 0
        try:
            os.close(r)
            os.setgroups([gid])
            os.setgid(gid)
            os.setuid(uid)
            with open(path, "rb") as fh:
                fh.read(1)
        except OSError as e:
            code = e.errno or errno.EACCES
        except Exception:
            code = errno.EACCES
        finally:
            try:
                os.write(w, b"%d" % code)
                os.close(w)
            except Exception:
                pass
            os._exit(0)
    os.close(w)
    try:
        raw = os.read(r, 16)
    finally:
        os.close(r)
        os.waitpid(pid, 0)
    try:
        return int(raw or b"0")
    except ValueError:
        return errno.EACCES


def store_gguf_files():
    try:
        return sorted(
            os.path.join(STORE, n)
            for n in os.listdir(STORE)
            if n.endswith(".gguf")
        )
    except OSError:
        return []


def store_problems(uid, gid):
    """Check ownership and modes on the store directories and .gguf files."""
    problems = []

    for label, path in (("home", HOME_DIR), ("store", STORE)):
        try:
            st = os.stat(path)
        except OSError as e:
            problems.append(
                Problem(
                    f"{label} missing",
                    f"{path}: {e.strerror}",
                    manual=f"sudo install -d -o root -g {SERVICE_USER} -m {STORE_MODE:04o} {path}",
                )
            )
            return problems

        mode = stat.S_IMODE(st.st_mode)
        if (st.st_uid, st.st_gid) != (0, gid):
            problems.append(
                Problem(
                    f"{label} ownership",
                    f"{path} is {st.st_uid}:{st.st_gid}, expected root:{SERVICE_USER}",
                    fix=lambda p=path: os.chown(p, 0, gid),
                )
            )

        if mode != STORE_MODE:
            detail = f"{path} is {mode:04o}, expected {STORE_MODE:04o}"
            if not mode & stat.S_IXGRP:
                detail += f"\n  group {SERVICE_USER} lacks +x (cannot traverse directory)"
            problems.append(
                Problem(
                    f"{label} mode",
                    detail,
                    fix=lambda p=path: os.chmod(p, STORE_MODE),
                )
            )

    for path in store_gguf_files():
        try:
            fst = os.stat(path)
        except OSError:
            continue
        fmode = stat.S_IMODE(fst.st_mode)
        wrong_own = (fst.st_uid, fst.st_gid) != (0, gid)
        wrong_mode = not (fmode & stat.S_IRGRP)
        denied = readable_as(uid, gid, path)

        if not (wrong_own or wrong_mode or denied):
            continue

        detail = f"{os.path.basename(path)} is {fst.st_uid}:{fst.st_gid} {fmode:04o}"
        if denied:
            detail += f" ({SERVICE_USER} cannot read: {os.strerror(denied)})"

        def fix_file(p=path):
            os.chown(p, 0, gid)
            os.chmod(p, MODEL_MODE)

        what = "model unreadable" if denied else "model ownership/mode"
        problems.append(Problem(what, detail, fix=fix_file))

    return problems
