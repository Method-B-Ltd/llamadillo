#!/bin/bash
# Install / swap / remove / purge test for llamadillo packages.
# Run as root on a disposable systemd + AppArmor host.
# Usage: sudo tests/install-test.sh [vulkan|cuda]
set -uo pipefail
shopt -s nullglob

backend="${1:-vulkan}"
root="$(cd "$(dirname "$0")/.." && pwd)"
arch="$(dpkg --print-architecture)"
other=$([ "$backend" = vulkan ] && echo cuda || echo vulkan)

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

pick_deb() {
    local matches=("$root"/$1)
    if [ "${#matches[@]}" -eq 0 ]; then
        return 1
    elif [ "${#matches[@]}" -gt 1 ]; then
        echo "multiple .deb files match $1; run 'just clean && just build' first" >&2
        exit 1
    fi
    printf '%s\n' "${matches[0]}"
}

common="$(pick_deb "llamadillo_*_all.deb")" || { echo "missing common .deb -- run 'just build'" >&2; exit 1; }
be="$(pick_deb "llamadillo-${backend}_*_${arch}.deb")" || { echo "missing $backend .deb -- run 'just build'" >&2; exit 1; }
be_other="$(pick_deb "llamadillo-${other}_*_${arch}.deb" || true)"

logdir="$(mktemp -d /tmp/llamadillo-test.XXXXXX)"
pass=0; fail=0
ok()  { echo "  PASS  $*"; pass=$((pass+1)); }
bad() { echo "  FAIL  $*"; fail=$((fail+1)); }
assert() { local msg="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$msg"; else bad "$msg"; fi; }
assert_not() { local msg="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$msg"; else ok "$msg"; fi; }
sec() { echo; echo "=== $* ==="; }
aap() { apparmor_parser -p /etc/apparmor.d/llamadillo 2>/dev/null; }
installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -qx 'install ok installed'; }

AI=(apt-get install -y -q --no-install-recommends)

sec "0. starting state"
echo "  arch=$arch backend=$backend aa-enabled=$(aa-enabled 2>&1)"
apt-get purge -y -q llamadillo llamadillo-vulkan llamadillo-cuda >/dev/null 2>&1
assert_not "no llamadillo package installed" installed llamadillo

sec "1. common alone"
"${AI[@]}" "$common" > "$logdir/common.log" 2>&1
rc=$?; grep -E '^E:|dpkg: error' "$logdir/common.log" | head -3
assert "install exited 0"                  test "$rc" -eq 0
assert "common installed"                  installed llamadillo
assert "user created"                      getent passwd llamadillo
assert "group created"                     getent group llamadillo
assert "uid < 1000"                        test "$(id -u llamadillo)" -lt 1000
assert "nologin shell"                     grep -qE '(nologin|false)$' < <(getent passwd llamadillo)
assert "unit shipped"                      test -f /usr/lib/systemd/system/llamadillo.service
assert "unit enabled"                      systemctl is-enabled llamadillo.service

ex="$(systemctl cat llamadillo.service 2>/dev/null | sed -n 's/^ExecStart=//p')"
assert "ExecStart uses --models-preset"    grep -q -- '--models-preset /etc/llamadillo/models.ini' <<< "$ex"
assert_not "ExecStart omits --models-dir"  grep -q -- '--models-dir' <<< "$ex"
assert "server.conf sets MODELS_DIR"       grep -q '^LLAMA_ARG_MODELS_DIR=/var/lib/llamadillo/models$' /etc/llamadillo/server.conf
assert "server.conf is a conffile"         grep -q server.conf < <(dpkg-query -W -f='${Conffiles}' llamadillo)
assert_not "service not started"           systemctl is-active --quiet llamadillo.service
assert_not "no llama-server binary yet"    test -e /usr/lib/llamadillo/llama-server
assert "model store exists"                test -d /var/lib/llamadillo/models
assert "both profiles shipped"             test -f /etc/apparmor.d/llamadillo -a -f /etc/apparmor.d/usr.lib.llamadillo.llama
assert "4 conffiles registered"            test "$(dpkg-query -W -f='${Conffiles}' llamadillo | grep -c .)" -ge 4

assert "CLI shipped"                       test -x /usr/bin/llamadillo
assert "entry point is regular file"       test -f /usr/bin/llamadillo -a ! -L /usr/bin/llamadillo
assert "private package shipped"           test -f /usr/share/llamadillo/llamadillo/cli.py
assert_not "nothing in dist-packages"      test -e /usr/lib/python3/dist-packages/llamadillo
assert_not "no bytecode shipped"           grep -qE '\.pyc$|__pycache__' < <(dpkg -L llamadillo)
assert "man1 page shipped"                 test -f /usr/share/man/man1/llamadillo.1.gz
assert "man8 page shipped"                 test -f /usr/share/man/man8/llamadillo.service.8.gz

deps="$(dpkg-query -W -f='${Depends}' llamadillo)"
assert "Depends: python3 (>= 3.9)"         grep -qE 'python3 \(>= 3\.9\)' <<< "$deps"
assert "Depends: apparmor (>= 4.0)"        grep -qE 'apparmor \(>= 4\.0\)' <<< "$deps"
assert "apparmor abi 4.0 exists"           test -f /etc/apparmor.d/abi/4.0
assert "profiles declare abi 4.0"          grep -q '^abi <abi/4.0>,' /etc/apparmor.d/llamadillo /etc/apparmor.d/usr.lib.llamadillo.llama
assert "md5sums present"                   test -f /var/lib/dpkg/info/llamadillo.md5sums

help_out="$(llamadillo --help 2>&1)"
for v in doctor import dump; do
    assert "help lists $v"                 grep -q "$v" <<< "$help_out"
    assert "$v --help works"               llamadillo "$v" --help
done

bare_out="$(llamadillo 2>&1)"; bare_rc=$?
assert "bare invocation exits non-zero"    test "$bare_rc" -ne 0
assert "bare invocation prints usage"      grep -qi 'usage' <<< "$bare_out"
assert_not "no traceback on bare run"      grep -q 'Traceback' <<< "$bare_out"

dp_out="$(llamadillo dump --socket /nonexistent/x.sock 2>&1)"; dp_rc=$?
assert "dump exits 2 without service"      test "$dp_rc" -eq 2
assert "dump reports missing socket"       grep -qi 'no socket at' <<< "$dp_out"
assert_not "no traceback from dump"        grep -q 'Traceback' <<< "$dp_out"

doc_out="$(su -s /bin/sh -c 'llamadillo doctor --check' nobody 2>&1)"; doc_rc=$?
assert "doctor notes missing root"         grep -qi 'needs root' <<< "$doc_out"
assert_not "unprivileged doctor not ok"    grep -q 'No problems found' <<< "$doc_out"
assert "unprivileged doctor INCOMPLETE"    grep -q 'INCOMPLETE' <<< "$doc_out"
assert "unprivileged doctor non-zero"      test "$doc_rc" -ne 0
assert_not "no traceback from doctor"      grep -q 'Traceback' <<< "$doc_out"

assert_not "doctor rejects --check --fix"  llamadillo doctor --check --fix
assert_not "doctor rejects --check --preflight" llamadillo doctor --check --preflight
assert_not "import refuses unprivileged"   su -s /bin/sh -c 'llamadillo import /dev/null' nobody

sec "2. profile without backend fragment"
aa_json="$(aa-status --json 2>/dev/null || true)"
if grep -q llamadillo <<< "$aa_json" || grep -q llamadillo /sys/kernel/security/apparmor/profiles 2>/dev/null; then
    ok "base profile loaded"
else
    bad "base profile loaded"
fi
assert "profile parses without fragment"   apparmor_parser -QT /etc/apparmor.d/llamadillo

sec "3. install $backend backend"
"${AI[@]}" "$be" > "$logdir/backend.log" 2>&1
rc=$?; grep -E '^E:|dpkg: error' "$logdir/backend.log" | head -3
assert "install exited 0"                  test "$rc" -eq 0
assert "$backend installed"                installed "llamadillo-$backend"
assert "llama-server executable"           test -x /usr/lib/llamadillo/llama-server
assert_not "no /usr/bin/llama-server"      test -e /usr/bin/llama-server
assert_not "no /usr/bin/llama"             test -e /usr/bin/llama
assert_not "no man1/llama-server.1.gz"     test -e /usr/share/man/man1/llama-server.1.gz
assert_not "no man1/llama.1.gz"            test -e /usr/share/man/man1/llama.1.gz
assert "soname symlink preserved"          test -L /usr/lib/llamadillo/libllama.so.1
assert "systemd drop-in shipped"           test -f /usr/lib/systemd/system/llamadillo.service.d/10-backend.conf
assert "AppArmor fragment shipped"         test -f /etc/apparmor.d/llamadillo.d/backend
assert_not "fragment is not a conffile"    grep -q llamadillo.d < <(dpkg-query -W -f='${Conffiles}' "llamadillo-$backend")

llamadillo doctor --preflight >/dev/null 2>&1; pf_rc=$?
assert "doctor --preflight exits 0 or 4"   test "$pf_rc" -eq 0 -o "$pf_rc" -eq 4

prof="$(aap)"
assert "profile parses with fragment"      apparmor_parser -QT /etc/apparmor.d/llamadillo
assert "profile allows store listing"      grep -q '/var/lib/llamadillo/{,\*\*} r' <<< "$prof"
assert "fragment included in profile"      grep -qE 'dri|vulkan|mesa|nvidia' <<< "$prof"

if [ "$backend" = cuda ]; then
    aapc="$(grep -v '^[[:space:]]*#' <<< "$prof")"
    assert "profile grants /dev/nvidia-uvm"     grep -qE '/dev/nvidia-uvm +rw' <<< "$aapc"
    assert "profile denies nvidia-modprobe"     grep -q 'deny /usr/bin/nvidia-modprobe' <<< "$aapc"
    assert "profile grants proc devices"        grep -q 'devices r' <<< "$aapc"
    assert "profile grants mmap_min_addr"       grep -q 'mmap_min_addr r' <<< "$aapc"
    assert "profile grants PCI numa_node"       grep -q 'numa_node r' <<< "$aapc"
    assert "profile grants cuda-uvmfd socket"   grep -q 'type=seqpacket addr="@cuda-uvmfd-' <<< "$aapc"

    if [ ! -e /dev/nvidia-uvm ]; then
        assert "postinst flagged absent nvidia-uvm" grep -q '/dev/nvidia-uvm does not exist' "$logdir/backend.log"
    fi

    ccp="$(systemctl show -p Environment llamadillo.service | tr ' ' '\n' | sed -n 's/^CUDA_CACHE_PATH=//p')"
    assert "CUDA_CACHE_PATH in /var/cache/llamadillo" grep -q '^/var/cache/llamadillo/' <<< "$ccp"
    assert "cache dir writable in profile"      grep -q '/var/cache/llamadillo/{,\*\*} rwk' <<< "$aapc"
fi

devs="$(/usr/lib/llamadillo/llama-server --list-devices 2>/dev/null | tr -s ' \n' ' ')"
if [ "$backend" = vulkan ]; then
    icds=(/usr/share/vulkan/icd.d/*.json /etc/vulkan/icd.d/*.json)
    if [ "${#icds[@]}" -eq 0 ]; then
        assert "postinst warned missing Vulkan ICD" grep -q 'no vulkan driver' "$logdir/backend.log"
        assert "--list-devices reports (none)"      grep -q '(none)' <<< "$devs"
    fi
elif ldd /usr/lib/llamadillo/libggml-cuda.so 2>/dev/null | grep -q 'not found'; then
    assert "postinst named missing libcudart"   grep -q 'libcudart.so' "$logdir/backend.log"
    assert "postinst noted CPU fallback"        grep -q 'will still start' "$logdir/backend.log"
    assert "--list-devices reports (none)"      grep -q '(none)' <<< "$devs"
fi

sec "4. service confinement"
systemctl restart llamadillo.service >/dev/null 2>&1
sleep 3
denials="$(journalctl -k -n 400 --no-pager 2>/dev/null | grep -ci 'apparmor="DENIED".*llama' || true)"
assert "no AppArmor denials"               test "${denials:-0}" -eq 0
assert "unit requests llamadillo profile"  grep -q llamadillo < <(systemctl show -p AppArmorProfile llamadillo.service)

sec "5. swap $backend -> $other"
if [ -n "$be_other" ]; then
    "${AI[@]}" "$be_other" > "$logdir/swap.log" 2>&1
    rc=$?; grep -E '^E:|dpkg: error' "$logdir/swap.log" | head -3
    assert "swap exited 0"                 test "$rc" -eq 0
    assert "$other installed"              installed "llamadillo-$other"
    assert_not "$backend installed"        installed "llamadillo-$backend"
    assert "llama-server still present"    test -x /usr/lib/llamadillo/llama-server

    newmark=$([ "$other" = cuda ] && echo nvidia || echo mesa)
    oldmark=$([ "$other" = cuda ] && echo mesa || echo nvidia)
    frag="$(grep -v '^[[:space:]]*#' /etc/apparmor.d/llamadillo.d/backend)"
    assert "fragment has $other rules"     grep -qi "$newmark" <<< "$frag"
    assert_not "fragment has $backend rules" grep -qi "$oldmark" <<< "$frag"

    # Purging the replaced backend must not delete the active backend's fragment.
    dpkg --purge "llamadillo-$backend" >/dev/null 2>&1 || true
    assert "active fragment survives old backend purge" test -f /etc/apparmor.d/llamadillo.d/backend
    assert "profile still parses"          apparmor_parser -QT /etc/apparmor.d/llamadillo
    swapped="$other"
else
    echo "  SKIP  no $other .deb for $arch"
    swapped="$backend"
fi

sec "6. remove (not purge)"
apt-get remove -y -q "llamadillo-$swapped" > "$logdir/rm.log" 2>&1
rc=$?; grep -E '^E:|dpkg: error' "$logdir/rm.log" | head -3
assert "remove exited 0"                   test "$rc" -eq 0
assert_not "service stopped"               systemctl is-active --quiet llamadillo.service
assert_not "binaries removed"              test -e /usr/lib/llamadillo/llama-server
assert_not "fragment removed"              test -e /etc/apparmor.d/llamadillo.d/backend
assert_not "drop-in removed"               test -e /usr/lib/systemd/system/llamadillo.service.d/10-backend.conf
assert "common remains installed"          installed llamadillo
assert "profile parses after remove"       apparmor_parser -QT /etc/apparmor.d/llamadillo
assert "conffiles preserved"               test -f /etc/llamadillo/models.ini

sec "7. purge"
apt-get purge -y -q "llamadillo-$swapped" llamadillo > "$logdir/purge.log" 2>&1
rc=$?; grep -E '^E:|dpkg: error' "$logdir/purge.log" | head -3
assert "purge exited 0"                    test "$rc" -eq 0
assert_not "common gone"                   installed llamadillo
assert_not "/etc/llamadillo gone"          test -d /etc/llamadillo
assert_not "profile gone"                  test -e /etc/apparmor.d/llamadillo
assert_not "unit gone"                     test -e /usr/lib/systemd/system/llamadillo.service

sec "done"
apt-get purge -y -q llamadillo llamadillo-vulkan llamadillo-cuda >/dev/null 2>&1
printf 'RESULT: %d passed, %d failed\n' "$pass" "$fail"
if [ "$fail" -eq 0 ]; then
    rm -rf "$logdir"
    exit 0
fi
echo "logs: $logdir"
exit 1
