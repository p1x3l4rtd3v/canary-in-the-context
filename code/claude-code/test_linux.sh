#!/bin/sh
# Runs the guard checks on Linux in throwaway containers (Docker), with the repo mounted read-only.
#
# Usage: code/claude-code/test_linux.sh [unit|live|all]     (default: unit)
#   unit: test_hook.py in python:3.12-slim (Debian, /bin/sh is dash, GNU grep) and in
#         python:3.12-alpine (/bin/sh is busybox ash, busybox grep), as an unprivileged user, on a
#         read-only root file system with a scratch /tmp, without network and without a syslog
#         daemon (so every halt also exercises a logger that cannot deliver).
#   live: tests/live/claude_code_live.sh direct hook, then direct hook guard-missing, with Claude Code
#         ($CC_VERSION, default 2.1.348) in a node:22-bookworm-slim image built once (ht-guard-live);
#         the build is the only step that uses the network, the run has none (scripted local model).
#         A small listener on /dev/log (started as root, the tests then run as the node user) records
#         the syslog alerts, so the run also shows whether the guard's backgrounded alert arrives.
# Images are pulled when missing. Containers run with --rm and are removed on interrupt. Exit 1 when
# any case FAILs.
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
CC_VERSION=${CC_VERSION:-2.1.348}
RUNS=ht-guard-$$
LIVE_IMAGE=ht-guard-live:$CC_VERSION
trap 'docker ps -aq --filter "label=$RUNS" | xargs docker rm -f >/dev/null 2>&1' EXIT
trap 'exit 130' HUP INT TERM
FAIL=0

image() {   # pull when missing; print the digest
  docker image inspect "$1" >/dev/null 2>&1 || docker pull -q "$1" >/dev/null || return 1
  docker image inspect --format '{{index .RepoDigests 0}} {{.Architecture}}' "$1"
}

box() {   # <image> <user> <command>: one container, no network, repo read-only, scratch /tmp only
  docker run --rm --init --label "$RUNS" --network none --read-only --user "$2" \
    --tmpfs /tmp:rw,exec,size=512m -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$REPO:/repo:ro" "$1" sh -c "$3"
}

unit() {
  for img in python:3.12-slim python:3.12-alpine; do
    echo "== $img $(image "$img")"
    box "$img" 65534:65534 '
      echo "   /bin/sh -> $(readlink -f /bin/sh); $(python3 -V); $(uname -m); grep: $( (grep -V 2>/dev/null || readlink -f "$(command -v grep)") | head -n 1)"
      [ -x /usr/bin/dpkg ] && echo "   dash $(dpkg-query -W -f "\${Version}" dash)"
      [ -e /bin/busybox ] && echo "   $(busybox | head -n 1)"
      echo "   logger: $(command -v logger || echo absent); /dev/log: $( [ -e /dev/log ] && echo present || echo absent)"
      python3 /repo/code/claude-code/test_hook.py > /tmp/out.txt; rc=$?
      grep -v "^PASS" /tmp/out.txt
      grep "guard (" /tmp/out.txt | sed "s/^\([A-Z]*\)  guard (\([^)]*\)).*/\2 \1/" | sort | uniq -c | sed "s/^/   guard cases: /"
      echo "   all cases: $(grep -c ^PASS /tmp/out.txt) PASS, $(grep -c ^FAIL /tmp/out.txt) FAIL, $(grep -c ^SKIP /tmp/out.txt) SKIP; exit $rc"
      exit $rc' || FAIL=1
  done
}

live() {
  base=node:22-bookworm-slim
  echo "== live: $base $(image "$base")"
  if ! docker image inspect "$LIVE_IMAGE" >/dev/null 2>&1; then
    printf 'FROM %s\nRUN apt-get update && apt-get install -y --no-install-recommends python3 openssl perl procps && rm -rf /var/lib/apt/lists/*\nRUN npm install -g @anthropic-ai/claude-code@%s\n' \
      "$base" "$CC_VERSION" | docker build -q -t "$LIVE_IMAGE" - >/dev/null || { echo "FAIL  image build"; FAIL=1; return; }
  fi
  box "$LIVE_IMAGE" 0 '
    echo "   claude $(claude --version | head -n 1); /bin/sh -> $(readlink -f /bin/sh); dash $(dpkg-query -W -f "\${Version}" dash); $(python3 -V); $(uname -m)"
    python3 -c "
import os, socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind(\"/dev/log\"); os.chmod(\"/dev/log\", 0o666)
f = open(\"/tmp/syslog.txt\", \"ab\", 0)
while True: f.write(s.recv(65536) + b\"\n\")" &
    sleep 1
    export HT_WORK=/tmp/work HT_OUTSIDE=/tmp/outside HT_SANDBOX=/tmp/sandbox
    rc=0
    for c in "" guard-missing; do
      : > /tmp/syslog.txt
      setpriv --reuid=node --regid=node --clear-groups /repo/tests/live/claude_code_live.sh direct hook $c || rc=1
      sleep 1
      echo "   syslog alerts: $(grep -c honeytoken /tmp/syslog.txt)"
      grep -o "honeytoken [A-Z].*" /tmp/syslog.txt | sed "s/^/      /"
    done
    exit $rc' || FAIL=1
}

case ${1:-unit} in
  unit) unit ;;
  live) live ;;
  all) unit; live ;;
  *) echo "usage: $0 [unit|live|all]"; exit 2 ;;
esac
exit $FAIL
