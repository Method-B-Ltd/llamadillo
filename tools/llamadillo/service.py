import http.client
import json
import os
import socket
import subprocess
from urllib.parse import urlsplit

from .const import CONF, EX_UNREACHABLE, SERVICE_USER, SOCK, UNIT
from .output import die


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path, timeout=20):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._sock_path)


def read_conf(path=CONF):
    """Parse systemd EnvironmentFile key=value pairs (last assignment wins)."""
    conf = {}
    try:
        with open(path) as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                conf[k.strip()] = v
    except OSError:
        pass
    return conf


def discovery_enabled(conf=None):
    if conf is None:
        conf = read_conf()
    return bool(conf.get("LLAMA_ARG_MODELS_DIR"))


def resolve_endpoint(sock_path, url, conf=None):
    """Return (sock_path, url) using server.conf when the default socket is absent."""
    if url:
        return None, url
    if sock_path and (sock_path != SOCK or os.path.exists(sock_path)):
        return sock_path, None

    if conf is None:
        conf = read_conf()
    host = conf.get("LLAMA_ARG_HOST", "")
    if host.startswith("/"):
        return host, None
    if host:
        port = conf.get("LLAMA_ARG_PORT") or "8080"
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        elif ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return None, f"http://{host}:{port}"
    return sock_path or SOCK, None


def fetch_models(sock_path, url, conf=None, soft=False):
    """Fetch /v1/models over Unix socket or HTTP. Returns None if soft=True."""
    def fail(msg, hint=None):
        if soft:
            return None
        die(msg, EX_UNREACHABLE, hint)

    if conf is None:
        conf = read_conf()
    sock_path, url = resolve_endpoint(sock_path, url, conf)

    headers = {"Accept": "application/json", "Connection": "close"}
    api_key = conf.get("LLAMA_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    if url:
        parts = urlsplit(url)
        cls = (
            http.client.HTTPSConnection
            if parts.scheme == "https"
            else http.client.HTTPConnection
        )
        base = parts.path.rstrip("/")
        path = f"{base}/v1/models"
        conn = cls(parts.netloc, timeout=20)
        target = url
    else:
        if not os.path.exists(sock_path):
            return fail(f"no socket at {sock_path}")
        conn = _UnixHTTPConnection(sock_path, timeout=20)
        path = "/v1/models"
        target = sock_path

    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        status, reason = resp.status, resp.reason
    except PermissionError:
        return fail(f"permission denied on {target} (run as root or join group {SERVICE_USER})")
    except Exception as e:
        return fail(f"cannot reach {target}: {e}")
    finally:
        conn.close()

    if status != 200:
        return fail(f"server returned HTTP {status} {reason}")
    try:
        return json.loads(body)
    except ValueError as e:
        return fail(f"invalid JSON from {target}: {e}")


def systemd_props(*names):
    """Return systemctl show properties for the service unit, or {}."""
    try:
        out = subprocess.run(
            ["systemctl", "show", "--no-pager"]
            + [f"-p{n}" for n in names]
            + [UNIT],
            capture_output=True, text=True, timeout=20,
        ).stdout
    except Exception:
        return {}
    props = {}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k:
            props[k] = v
    return props
