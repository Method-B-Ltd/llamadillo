import os

PROG = "llamadillo"
SOCK = "/run/llamadillo/llama.sock"
CONF = "/etc/llamadillo/server.conf"
MODELS_INI = "/etc/llamadillo/models.ini"
HOME_DIR = "/var/lib/llamadillo"
STORE = os.path.join(HOME_DIR, "models")
XDG_CACHE = "/var/cache/llamadillo/xdg"
LIBDIR = "/usr/lib/llamadillo"
SERVER = os.path.join(LIBDIR, "llama-server")
GGML_VULKAN = os.path.join(LIBDIR, "libggml-vulkan.so")
GGML_CUDA = os.path.join(LIBDIR, "libggml-cuda.so")
UNIT = "llamadillo.service"
SERVICE_USER = "llamadillo"
DEFAULT_GROUPS = ("render", "video")
APPARMOR_PROFILES = "/sys/kernel/security/apparmor/profiles"
VULKAN_ICD_DIRS = ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d")
NVIDIA_UVM = "/dev/nvidia-uvm"
STORE_MODE = 0o2750
MODEL_MODE = 0o640
GGUF_MAGIC = b"GGUF"
INTERNAL_KEYS = ("log-colors",)

# Exit codes: 0 ok, 1 usage/env, 2 unreachable, 3 nothing to print, 4 problems
EX_OK, EX_USAGE, EX_UNREACHABLE, EX_EMPTY, EX_PROBLEMS = 0, 1, 2, 3, 4
