#!/bin/bash
# Build a QNX 8.0 QEMU image with mkqnximage, then add the sshd-auth fix.
# From the tutorial "Run QNX 8.0 on Windows with WSL2 and capture your first
# kernel trace" (dev.to, steps 4).  Adapted: this VM has no KVM and little
# memory, so the run script uses -m 512M (see run.sh).
#
# STATUS: NOT YET RUN — requires QNX SDP 8.0 (qcc, mkqnximage).  The SDP
# install is blocked on myQNX credentials; see ../README.md.
set -euo pipefail

source ~/qnx800/qnxsdp-env.sh

mkdir -p ~/qnxvm
cd ~/qnxvm

if [ ! -f ~/.ssh/id_ed25519.pub ]; then
    ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""
fi

# First build (must run in an empty folder).
mkqnximage --type=qemu --arch=x86_64 --ssh-ident="$HOME/.ssh/id_ed25519.pub" --build

# The stock image cannot accept SSH logins: it lacks sshd-auth, a helper
# that sshd refuses to start without.  Add it plus the links sshd looks
# for in /usr/libexec, then rebuild.
cat >> local/snippets/ifs_env.custom <<'EOF'
procmgr_symlink /system/bin/sshd-session /usr/libexec/sshd-session
procmgr_symlink /system/bin/sshd-auth /usr/libexec/sshd-auth
EOF

cat >> local/snippets/system_files.custom <<'EOF'
bin/sshd-auth=usr/libexec/sshd-auth
EOF

mkqnximage --build

ls output/ifs.bin output/disk-qemu.vmdk
grep sshd-auth output/build/system.build output/build/ifs.build
echo "image OK"
