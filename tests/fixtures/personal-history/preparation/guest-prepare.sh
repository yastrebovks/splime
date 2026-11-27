#!/bin/sh
# FUTURE ONLY. Must run as root inside the exact own guest, never on Mac.
set -eu
[ "${1-}" = --offline ] && [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = aarch64 ] && [ "$(id -u)" = 0 ]
/opt/splime-control/bin/preparation-admission --exact-plan --step install_engine || exit 78
# This trusted Host/rights bridge is a MISSING mandatory future component.
# It must verify server-owned physical enrolment/current rights; no local flag or
# JSON PASS file is accepted. Absent bridge fails before any preparation effect.
cd /opt/splime-inputs
sha256sum -c artifact-checksums.sha256
# Missing Docker integrity pin intentionally prevents a complete checksums file.
/opt/splime-control/bin/preparation-admission --exact-plan --verified-artifact-closure || exit 78
install -d -m 0700 /opt/splime /run/splime72 /var/lib/splime72/docker
# Local archives only, no apt/pip network, curl, pull or inherited provisioner.
tar --no-same-owner -xzf artifacts/python.tar.gz -C /opt/splime
/opt/splime/python/bin/python3.13 -m pip install --no-index --require-hashes --no-deps --find-links artifacts/wheels -r requirements-linux-aarch64.lock
/opt/splime/python/bin/python3.13 -m pip install --no-index --no-deps artifacts/sdk/splime-0.6.0.dev44-py3-none-any.whl
tar --no-same-owner -xzf artifacts/docker.tgz -C /opt/splime
install -m 0600 daemon.json /run/splime72/daemon.json
install -m 0600 seccomp.json /run/splime72/seccomp.json
nft -f deny-egress.nft
apparmor_parser -r apparmor.profile
# No daemon launch here: existing Host/HostIO-owned launch must bind process tree,
# PID/boot/command/socket inode, current admission, helper ends and retained disk.
echo prepared_inputs_only_not_ready
