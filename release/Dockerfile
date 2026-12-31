# The release kit's container: only what make-image.sh needs (no compilers: the player comes prebuilt).
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 python3-pil python3-numpy squashfs-tools xorriso genisoimage \
    && rm -rf /var/lib/apt/lists/*
