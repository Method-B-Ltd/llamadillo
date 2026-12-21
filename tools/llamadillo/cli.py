import argparse

from .const import EX_OK, EX_USAGE, PROG, SOCK
from .doctor import cmd_doctor
from .dump import cmd_dump
from .importer import cmd_import


def main():
    ap = argparse.ArgumentParser(
        prog=PROG,
        description="Administer the confined llama.cpp service.",
    )
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")

    def endpoint_flags(p):
        ep = p.add_mutually_exclusive_group()
        ep.add_argument(
            "--socket", default=SOCK, metavar="PATH",
            help="Unix socket (default: %(default)s)",
        )
        ep.add_argument(
            "--url", metavar="URL",
            help="HTTP endpoint, e.g. http://127.0.0.1:8080",
        )

    d = sub.add_parser("doctor", help="check service, confinement, GPU, and model store")
    mode = d.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="report only; exit 4 on problems")
    mode.add_argument("--fix", action="store_true", help="repair store permissions without prompting")
    mode.add_argument("--preflight", action="store_true", help="check backend prerequisites only")
    endpoint_flags(d)
    d.set_defaults(func=cmd_doctor)

    i = sub.add_parser("import", help="import model files into the store")
    i.add_argument("files", nargs="+", metavar="FILE", help="model file(s)")
    i.add_argument("--keep", action="store_true", help="copy instead of moving")
    i.add_argument("--force", action="store_true", help="overwrite and skip GGUF/space checks")
    i.set_defaults(func=cmd_import)

    p = sub.add_parser("dump", help="print running model presets as INI")
    p.add_argument("--all", action="store_true", help="include models already in models.ini")
    p.add_argument("--raw", action="store_true", help="keep internal router keys")
    p.add_argument("--list", action="store_true", help="list model ids and sources")
    endpoint_flags(p)
    p.set_defaults(func=cmd_dump)

    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        raise SystemExit(EX_USAGE)
    raise SystemExit(args.func(args) or EX_OK)
