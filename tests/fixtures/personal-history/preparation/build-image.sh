#!/bin/sh
# FUTURE own Linux guest only; no host candidate imports.
set -eu
[ "${1-}" = --offline ] && [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = aarch64 ] && [ "$(id -u)" = 0 ]
cd /opt/splime-inputs
/opt/splime-control/bin/preparation-admission --exact-plan --step build_image || exit 78
[ -f rootfs.manifest.sha256 ] || { echo trusted_rootfs_output_missing >&2; exit 78; }
sha256sum -c rootfs.manifest.sha256
# Addressed own Engine only. No ambient context, pull, cache/network or VM action.
/opt/splime/docker/docker --host unix:///run/splime72/engine.sock build --network none --pull=false --no-cache --tag splime-qualification12:prepare72 .
/opt/splime/docker/docker --host unix:///run/splime72/engine.sock image inspect splime-qualification12:prepare72
# Trusted preparation must save immutable image digest/expanded bytes, notices,
# engine identity and readback; successful build is NOT backend qualification.
