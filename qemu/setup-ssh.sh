# QNX-side SSH setup (run ON THE QNX CONSOLE, not on the Linux host).
#
# The stock /system/etc/ssh/sshd_config has UsePAM yes, and the stock sshd
# crashes at every boot (you will see "Memory fault (core dumped)" after
# "---> Starting sshd").  The fix is to run your own sshd with PAM off.
#
# From the tutorial (step 6).  Paste this whole block into the QNX console
# at the '#' prompt.  If the paste comes out garbled, paste one `cat` block
# at a time.
#
# After it, from the Linux host:  ssh -p 2222 root@localhost uname -a
# (answer `yes` to the host-key question).  The sshd started here does not
# survive a reboot: after every boot, run `sh /data/home/root/start_ssh.sh`
# on the console again.  Rebuilding the image erases /data, so repeat this
# step after a rebuild.
#
# STATUS: NOT YET RUN — requires a booted QNX image (needs SDP 8.0).

cat > /data/home/root/sshd_nopam.conf <<'EOF'
HostKey /data/var/ssh/ssh_host_ed25519_key
UsePAM no
PasswordAuthentication no
PidFile none
AuthorizedKeysFile .ssh/authorized_keys
Subsystem sftp /system/bin/sftp-server
SshdSessionPath /system/bin/sshd-session
PermitUserEnvironment yes
EOF

cat > /data/home/root/.ssh/environment <<'EOF'
PATH=/proc/boot:/system/bin
EOF

chmod 600 /data/home/root/.ssh/environment

cat > /data/home/root/start_ssh.sh <<'EOF'
/system/bin/sshd -D -e -f /data/home/root/sshd_nopam.conf > /tmp/sshd.log 2>&1 &
EOF

sh /data/home/root/start_ssh.sh
