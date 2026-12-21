import os

from .const import CONF, EX_EMPTY, EX_OK, INTERNAL_KEYS, MODELS_INI, PROG, STORE, UNIT
from .output import die, warn
from .service import discovery_enabled, fetch_models, read_conf


def clean_preset(preset, keep_internal):
    if keep_internal:
        return preset.rstrip("\n")
    out = []
    for line in preset.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in INTERNAL_KEYS:
            continue
        out.append(line)
    return "\n".join(out).rstrip("\n")


def cmd_dump(args):
    """Print the running service's model presets as INI."""
    conf = read_conf()
    data = fetch_models(args.socket, args.url, conf=conf)
    data = (data or {}).get("data") or []
    if not data:
        if discovery_enabled(conf):
            hint = (
                f"Import a .gguf and restart:\n"
                f"  sudo {PROG} import Model.gguf\n"
                f"  sudo systemctl restart {UNIT}"
            )
        else:
            hint = (
                f"Discovery is off in {CONF} and {MODELS_INI} defines no models.\n"
                f"Add a section to {MODELS_INI} or set LLAMA_ARG_MODELS_DIR={STORE}."
            )
        die("server reports no models", EX_EMPTY, hint)

    if args.list:
        width = max(len(str(m.get("id", ""))) for m in data)
        for m in data:
            print(f"{m.get('id', '?'):<{width}}  {m.get('source', '?')}")
        return EX_OK

    wanted = [m for m in data if args.all or m.get("source") == "models_dir"]
    if not wanted:
        die(
            f"all models are already defined in {os.path.basename(MODELS_INI)}",
            EX_EMPTY,
            "Pass --all to include them.",
        )

    chunks = []
    for m in wanted:
        preset = (m.get("status") or {}).get("preset")
        if not preset:
            warn(f"no preset reported for {m.get('id')!r}; skipped")
            continue
        chunks.append(clean_preset(preset, args.raw))

    if not chunks:
        die("server reported no presets", EX_EMPTY)

    print("\n\n".join(chunks))
    return EX_OK
