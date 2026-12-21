import sys

from .const import EX_USAGE, PROG


def warn(msg):
    print(f"{PROG}: {msg}", file=sys.stderr)


def die(msg, code=EX_USAGE, hint=None):
    warn(msg)
    if hint:
        print(hint, file=sys.stderr)
    raise SystemExit(code)


def row(label, value):
    print(f"  {label:<13} {value}")
