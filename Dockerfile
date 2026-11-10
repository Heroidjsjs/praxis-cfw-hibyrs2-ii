# The build / test environment (Linux, amd64: the toolchain the CFW is built and tested with). ./dev.sh runs it.
# No Monkey's Audio encoder in Ubuntu 24.04: the APE test skips.
FROM --platform=linux/amd64 ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential nasm gcc-mipsel-linux-gnu binutils-mipsel-linux-gnu libc6-dev-mipsel-cross make pkg-config git ca-certificates \
      python3 python3-pil python3-numpy squashfs-tools xorriso genisoimage \
      ffmpeg flac lame busybox qemu-user mtools dosfstools exfatprogs ntfs-3g \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /w
