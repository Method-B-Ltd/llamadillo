# Build llamadillo Debian packages from upstream llama.cpp GitHub releases.
# Env overrides: DEB_HOST_ARCH=arm64  DEB_REVISION=2  CUDA_SERIES=12.8  GITHUB_TOKEN=...

here := justfile_directory()
py   := "python3 " + quote(here / "scripts/build.py")

_default:
    @just --list --unsorted

# Newest upstream release tag.
latest:
    @{{ py }} latest

# Newest upstream nightly carrying both backends for DEB_HOST_ARCH.
nightlies:
    @{{ py }} nightlies

# List recent upstream releases and nightlies.
releases:
    @{{ py }} releases

# List Linux backend assets for a tag (defaults to VERSION).
assets tag="":
    @{{ py }} assets {{ quote(tag) }}

# Update VERSION to the newest release or nightly and reset DEB_REVISION.
bump kind="release":
    @{{ py }} bump {{ quote(kind) }}

# Download, verify, and unpack the upstream tarball.
fetch tag="" backend="vulkan":
    @{{ py }} fetch {{ quote(tag) }} {{ quote(backend) }}

# Build llamadillo (Architecture: all).
build-common tag="":
    @{{ py }} build-common {{ quote(tag) }}

# Build llamadillo-<backend> for DEB_HOST_ARCH.
build-backend backend tag="":
    @{{ py }} build-backend {{ quote(backend) }} {{ quote(tag) }}

# Build common and every available backend for DEB_HOST_ARCH.
build tag="":
    @{{ py }} build {{ quote(tag) }}

# Inspect and lint every built .deb.
check:
    @{{ py }} check

# Remove stage/ and built .deb files.
clean:
    @{{ py }} clean

# Remove stage/, built .deb files, and cached upstream artefacts.
distclean:
    @{{ py }} distclean
