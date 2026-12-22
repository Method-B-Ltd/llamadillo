# llamadillo

llamadillo is a wrapper around [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server` to provide a well-behaved system service with good security defaults. The intended use is for developer machines or to back agentic workflows. Despite the hardening, it is not recommended for multi-user environments where there are concerns about trust or resource fairness - consider other solutions like vLLM for that.

## What it provides

- **Confined system service**: runs `llama-server` as a dedicated unprivileged user under systemd hardening and AppArmor profiles, with a read-only model store and device access limited to the selected GPU backend.
- **No network access by default**: runs in a private network namespace and listens on a Unix socket (`/run/llamadillo/llama.sock`) accessible only to `root` and members of the `llamadillo` group.
- **Router mode**: serves `.gguf` models from `/var/lib/llamadillo/models` with configuration in `/etc/llamadillo/`.
- **Split Debian packages**: repackages unmodified `ggml-org/llama.cpp` release artefacts into `llamadillo` (common files and CLI) plus mutually exclusive GPU backend packages (`llamadillo-vulkan` or `llamadillo-cuda`), with upstream binaries kept off `PATH` under `/usr/lib/llamadillo`.

## Requirements

- Tested on Ubuntu 24.04 and Ubuntu 26.04 (`amd64` and `arm64`).
- Host GPU drivers (and CUDA runtime libraries, if using CUDA) are not bundled with our packages.

## Installation

Download `llamadillo_*_all.deb`, the matching backend package, and `SHA256SUMS` from [GitHub Releases](https://github.com/Method-B-Ltd/llamadillo/releases), then verify checksums:

```sh
sha256sum --ignore-missing -c SHA256SUMS
```

**`amd64` + Vulkan:**

```sh
sudo apt install ./llamadillo_*_all.deb ./llamadillo-vulkan_*_amd64.deb
```

**`arm64` + CUDA (e.g. DGX Spark):**

```sh
sudo apt install ./llamadillo_*_all.deb ./llamadillo-cuda_*_arm64.deb
```

Grant your user access to the Unix socket (log out and back in afterwards):

```sh
sudo adduser "$USER" llamadillo
```

To switch backends later, install the other backend package.

## Quick start

Import a `.gguf` model, restart the service, and run `llamadillo doctor` to check confinement, GPU visibility, and model store permissions:

```sh
sudo llamadillo import Model.gguf
sudo systemctl restart llamadillo
sudo llamadillo doctor
```

Query the API over the Unix socket:

```sh
curl --unix-socket /run/llamadillo/llama.sock http://localhost/v1/models
```

## Configuration and documentation

- Service options live in `/etc/llamadillo/server.conf` and model presets in `/etc/llamadillo/models.ini`.
- Run `llamadillo --help` for management commands, or `/usr/lib/llamadillo/llama` for upstream CLI subcommands.
- See `man 1 llamadillo` and `man 8 llamadillo.service` (including instructions for exposing loopback TCP).

## Licensing

Packaging and CLI are MIT-licensed; see [LICENSE](LICENSE) and [debian/copyright](debian/copyright) for details on the repackaged upstream binaries and the `llamadillo-cuda` backend.
