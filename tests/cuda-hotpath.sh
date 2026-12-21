#!/bin/bash
# CUDA inference hot-path check on a host with an NVIDIA GPU.
# Usage: sudo tests/cuda-hotpath.sh
set +e

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

log="$(mktemp /tmp/llamadillo-hotpath.XXXXXX.txt)"
smi_tmp="$(mktemp /tmp/llamadillo-smi.XXXXXX.txt)"
trap 'rm -f "$smi_tmp"' EXIT
exec > >(tee "$log") 2>&1

echo "### 1. versions"
uname -r
dpkg -l | awk '/^i.*llamadillo/{print $2, $3, $4}'

echo; echo "### 2. llamadillo doctor --check"
llamadillo doctor --check 2>&1 | sed 's/^/  /'
echo "  (exit: ${PIPESTATUS[0]})"

echo; echo "### 3. systemd unit state and device policy"
systemctl is-active llamadillo.service
systemctl show -p MainPID -p NRestarts -p ExecMainStatus \
               -p DevicePolicy -p DeviceAllow -p CapabilityBoundingSet \
               -p AmbientCapabilities -p Environment \
               llamadillo.service

echo; echo "### 4. --list-devices as llamadillo"
su -s /bin/sh -c '/usr/lib/llamadillo/llama-server --list-devices' llamadillo 2>&1

echo; echo "### 5. devices and caches"
ls -la /dev/nvidia* 2>&1 | sed 's/^/  /'
ls -lad /var/lib/llamadillo/.nv /var/cache/llamadillo/xdg /var/cache/llamadillo/xdg/* 2>&1 | sed 's/^/  /'

echo; echo "### 6. served models"
SOCK=/run/llamadillo/llama.sock
if [ ! -S "$SOCK" ]; then
    echo "  no socket at $SOCK; listeners:"
    ss -lxtnp 2>/dev/null | grep -i llama | sed 's/^/    /'
fi
MODELS="$(curl -sS --max-time 20 --unix-socket "$SOCK" http://localhost/v1/models 2>&1)"
echo "$MODELS" | head -c 800; echo
MODEL="$(printf '%s' "$MODELS" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin)["data"][0]["id"])
except Exception:
    pass
' 2>/dev/null)"
echo "  first model: ${MODEL:-<none>}"
ls -la /var/lib/llamadillo/models/ 2>&1 | sed 's/^/  /'

if [ -z "$MODEL" ]; then
    cat <<'NOMODEL'

No models configured. Import one and re-run:
  /usr/lib/llamadillo/llama download -hf ggml-org/Qwen3-0.6B-GGUF
  sudo llamadillo import <file>.gguf
  sudo systemctl restart llamadillo
  sudo tests/cuda-hotpath.sh
NOMODEL
    echo; echo "transcript: $log"
    exit 0
fi

echo; echo "### 7. completion request"
MARK="$(date '+%Y-%m-%d %H:%M:%S')"
sleep 1
(
    while :; do
        if nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader 2>/dev/null | grep -q .; then
            nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv 2>/dev/null
            break
        fi
        sleep 1
    done
) > "$smi_tmp" 2>&1 &
WATCH=$!

PAYLOAD="$(python3 -c '
import json, sys
print(json.dumps({
    "model": sys.argv[1],
    "messages": [{"role": "user", "content": "Reply with exactly: ok"}],
    "max_tokens": 24,
    "stream": False,
}))
' "$MODEL")"

curl -sS --max-time 600 --unix-socket "$SOCK" \
     -H 'Content-Type: application/json' \
     -d "$PAYLOAD" \
     http://localhost/v1/chat/completions 2>&1 | head -c 1200
echo
sleep 2
kill "$WATCH" 2>/dev/null
wait "$WATCH" 2>/dev/null

echo; echo "### 8. GPU usage"
sed 's/^/  /' "$smi_tmp" 2>/dev/null
nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv 2>&1 | sed 's/^/  /'
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv 2>&1 | sed 's/^/  /'

echo; echo "### 9. AppArmor denials since mark"
journalctl -k --since "$MARK" 2>/dev/null | grep DENIED | sed 's/^/  /' || true

echo; echo "### 10. server log"
journalctl -u llamadillo.service --since "$MARK" --no-pager 2>/dev/null |
    grep -iE 'cuda|offload|layer|device|backend|buffer|error|warn' | tail -40 | sed 's/^/  /'

echo; echo "transcript: $log"
