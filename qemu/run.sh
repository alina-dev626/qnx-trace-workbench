#!/bin/bash
# Start the QNX 8.0 QEMU image with user-mode networking.
# From the tutorial (step 5): mkqnximage --run uses bridge networking, which
# does not work here; this script forwards host port 2222 to the guest SSH.
#
# Adapted for this host: -m 512M (the tutorial uses 1G; this VM has ~300 MB
# free).  No KVM, so --cpu max with TCG software emulation.
#
# STATUS: NOT YET RUN — requires the image from build-image.sh (needs SDP 8.0).
# The QNX console appears on this terminal (a root shell, '#' prompt).
# At the prompt, check:  ifconfig vtnet0   (expect inet 10.0.2.15)
# Then in another terminal, start SSH on the guest:  sh /data/home/root/start_ssh.sh
# (see setup-ssh.sh).  Stop the VM with Ctrl-A then X.
set -euo pipefail

cd ~/qnxvm
qemu-system-x86_64 -smp 2 --cpu max -m 512M \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp::2222-:22 \
  -device virtio-net-pci,netdev=net0,mac=52:54:00:ff:98:86 \
  -pidfile output/qemu.pid -nographic -kernel output/ifs.bin -serial mon:stdio \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0
