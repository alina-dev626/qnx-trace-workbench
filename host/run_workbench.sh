#!/bin/bash
# QNX Trace Workbench — one-command end-to-end run.
#
#   ./run_workbench.sh [--inversion] [--duration SECONDS]
#
# What it does:
#   1. Cross-compiles guest/rtload.c with qcc (QNX SDP 8.0).
#   2. Builds the QEMU image with mkqnximage (first run only).
#   3. Boots QNX 8.0 in QEMU (TCG, user networking, SSH on host port 2222).
#   4. Starts the guest sshd (via the QEMU console).
#   5. Copies rtload to the guest, captures a kernel trace with tracelogger
#      while rtload runs, and copies the .kev file back.
#   6. Decodes it with traceprinter and generates report.html + report.json
#      with host/traceworkbench.py.
#
# Requirements: QNX SDP 8.0 installed at ~/qnx800, QEMU, an SSH key at
# ~/.ssh/id_ed25519 (see qemu/build-image.sh), python3.
#
# STATUS: TESTED end to end 2026-12-07 — clean and --inversion runs both
# exit 0 and produce ~/traces/report.html.  The console automation (step 4)
# is the fragile part: if SSH does not come up within 90 seconds, the
# script stops and tells you the manual command to run on the QNX console
# (sh /data/home/root/start_ssh.sh), then you can re-run with --resume to
# skip the boot.  When QEMU is already running (e.g. in a tmux session)
# with SSH up, steps 3-4 are skipped automatically.
set -euo pipefail

# NB: named WB_DIR, not SCRIPT_DIR -- qnxsdp-env.sh overwrites SCRIPT_DIR
# with the SDP install dir when sourced, which broke every path below.
WB_DIR="$(cd "$(dirname "$0")" && pwd)"
QNXVM="$HOME/qnxvm"
TRACE_DIR="$HOME/traces"
DURATION=10
EXTRA_ARGS=()
RESUME=0
while [ $# -gt 0 ]; do
    case "$1" in
        --inversion) EXTRA_ARGS+=(--inversion); shift ;;
        --resume) RESUME=1; shift ;;
        --duration) DURATION="$2"; shift 2 ;;
        *) echo "unknown arg: $1" >&2; exit 1 ;;
    esac
done

source "$HOME/qnx800/qnxsdp-env.sh"
mkdir -p "$TRACE_DIR"

# 1. Cross-compile the demo load.
if [ ! -x "$WB_DIR/../guest/rtload" ] || [ "$WB_DIR/../guest/rtload.c" -nt "$WB_DIR/../guest/rtload" ]; then
    echo "== building rtload =="
    qcc -Vgcc_ntox86_64 -o "$WB_DIR/../guest/rtload" "$WB_DIR/../guest/rtload.c"
fi

# 2. Build the image on first run.
if [ ! -f "$QNXVM/output/ifs.bin" ]; then
    echo "== building QNX image (first run) =="
    bash "$WB_DIR/../qemu/build-image.sh"
fi

SSH_OPTS="-i $HOME/.ssh/id_ed25519 -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=3"

# Helper: does the guest answer on SSH?
ssh_up() {
    ssh -p 2222 $SSH_OPTS root@localhost true 2>/dev/null
}

# 3. Boot QEMU if needed.  Prefer tmux (the console stays interactive so
# the sshd setup can be typed); fall back to nohup.
if ! ssh_up; then
    if ! pgrep -f "qemu-system-x86_64.*ifs\.bin" >/dev/null; then
        echo "== booting QNX in QEMU =="
        if [ "$RESUME" -eq 0 ]; then
            rm -f "$QNXVM/output/qemu.log"
        fi
        if command -v tmux >/dev/null; then
            tmux kill-session -t qnx-workbench 2>/dev/null || true
            tmux new-session -d -s qnx-workbench -x 120 -y 40 \
                "cd $QNXVM && bash $WB_DIR/../qemu/run.sh 2>&1 | tee output/qemu.log"
        else
            (cd "$QNXVM" && nohup ./run.sh > output/qemu.log 2>&1 &
             echo $! > output/qemu.pid)
        fi
    fi

    # 4. Wait for the '#' prompt, then start sshd on the console.
    echo "== waiting for the QNX console prompt =="
    for _ in $(seq 1 60); do
        if grep -q '^#' "$QNXVM/output/qemu.log" 2>/dev/null; then
            break
        fi
        sleep 2
    done
    if ! ssh_up; then
        echo "starting guest sshd via the console..."
        if tmux has-session -t qnx-workbench 2>/dev/null; then
            while IFS= read -r line; do
                tmux send-keys -t qnx-workbench -- "$line" Enter
                sleep 0.4
            done < "$WB_DIR/../qemu/setup-ssh.sh"
        elif [ -e /proc/$(cat "$QNXVM/output/qemu.pid" 2>/dev/null)/fd/0 ]; then
            printf 'sh /data/home/root/start_ssh.sh\n' > /proc/$(cat "$QNXVM/output/qemu.pid")/fd/0 2>/dev/null || true
        fi
        echo "If SSH is still down, switch to the QEMU console and run:"
        echo "    sh /data/home/root/start_ssh.sh"
        echo "then re-run this script with --resume."
    fi
fi

echo "== waiting for SSH on localhost:2222 =="
for _ in $(seq 1 45); do
    if ssh_up; then
        break
    fi
    sleep 2
done
ssh -p 2222 $SSH_OPTS root@localhost 'uname -a'

# 5. Copy rtload, capture a trace while it runs.
echo "== capturing trace (${DURATION}s) =="
scp -P 2222 $SSH_OPTS \
    "$WB_DIR/../guest/rtload" root@localhost:/tmp/rtload
ssh -p 2222 $SSH_OPTS root@localhost \
    "chmod +x /tmp/rtload && (tracelogger -w -s $((DURATION + 2)) -f /tmp/rtload.kev & sleep 1; /tmp/rtload -d $DURATION ${EXTRA_ARGS[*]}; wait) ; echo captured"
scp -P 2222 $SSH_OPTS root@localhost:/tmp/rtload.kev "$TRACE_DIR/rtload.kev"

# 6. Decode and report.
echo "== analyzing =="
cd "$TRACE_DIR"
traceprinter -f rtload.kev > rtload.txt
python3 "$WB_DIR/traceworkbench.py" rtload.txt \
    --html "$TRACE_DIR/report.html" --json "$TRACE_DIR/report.json"
echo "report: $TRACE_DIR/report.html"
