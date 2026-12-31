#!/bin/sh
# dev.sh CMD...  : run CMD in the build container (Dockerfile), the repo at /w, as root (unsquashfs keeps owners).
#   ./dev.sh ./build.sh stock/rs2ii.upt     the whole CFW from your own HiBy firmware file
#   ./dev.sh ./test.sh                      every suite
#   ./dev.sh sh -c 'cd player && sh build.sh && python3 -m unittest test_player.T.test_lyrics'
# privileged: the tests mount tmpfs cards and filesystem images
# needs Docker (Docker Desktop or OrbStack on a Mac; Apple silicon runs it under Rosetta)
set -e                                  # also when run as "sh dev.sh"
cd "$(dirname "$0")"
docker build -q --platform linux/amd64 -t rs2ii-dev . >/dev/null
exec docker run --rm --privileged --platform linux/amd64 -v "$PWD":/w -w /w ${RS2_DOCKER_ARGS:-} rs2ii-dev "$@"
