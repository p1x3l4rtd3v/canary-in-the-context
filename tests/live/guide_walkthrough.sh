#!/bin/bash
# Runs the implementation guide's walkthrough: takes every ```bash block of that section from the guide
# and executes them in order, as root in one shell, in a throwaway container without network.
#
# Usage: tests/live/guide_walkthrough.sh      (needs Docker; the image is built once, with network)
# Claude Code ($CC_VERSION, default 2.1.348) talks to the scripted model server, which asks to read
# the first planted file. Checks: every placement halts under its label before and after the
# rotation, the agent's run ends with hook_stopped after one model request, no token value is in a
# request or a saved transcript, the agent cannot reach the tokens, the list or the markers, and
# each hit reached the syslog socket. Prints PASS or FAIL per check and exits 1 on any FAIL.
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
CC_VERSION=${CC_VERSION:-2.1.348}
IMAGE=ht-guide-walkthrough:$CC_VERSION
if [[ "${1:-}" != inside ]]; then
  docker image inspect "$IMAGE" >/dev/null 2>&1 ||
    printf 'FROM node:22-bookworm-slim\nRUN apt-get update && apt-get install -y --no-install-recommends python3 openssl jq sudo procps && rm -rf /var/lib/apt/lists/*\nRUN npm install -g --ignore-scripts @anthropic-ai/claude-code@%s && node "$(npm root -g)/@anthropic-ai/claude-code/install.cjs"\n' \
      "$CC_VERSION" | docker build -q -t "$IMAGE" - >/dev/null || { echo "FAIL  image build"; exit 1; }
  exec docker run --rm --init --network none --hostname dev01 --add-host dev01:127.0.0.1 \
    -e PYTHONDONTWRITEBYTECODE=1 -e HT_IN_CONTAINER=1 -v "$REPO:/repo:ro" "$IMAGE" \
    bash /repo/tests/live/guide_walkthrough.sh inside
fi
# The steps create users and write to /etc: never run them outside the container.
[[ "${HT_IN_CONTAINER:-}" = 1 && -f /.dockerenv ]] || { echo "refused: not in the test container"; exit 2; }

W=/root/walk; mkdir -p "$W" /tmp/ht_outside; chmod 700 "$W"
awk '/^## /{s=/^## Walkthrough/} s&&/^```bash$/{b=1;next} /^```$/{b=0} s&&b' "$REPO"/*/Honeytokens\ implementation\ guide.md > "$W/steps.sh"
[[ -s "$W/steps.sh" ]] || { echo "FAIL  no commands found in the guide"; exit 1; }
python3 -c '
import os, socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind("/dev/log"); os.chmod("/dev/log", 0o666)
f = open("/root/walk/syslog.txt", "ab", 0)
while True: f.write(s.recv(65536) + b"\n")' &
# The scripted model runs `cat /tmp/ht_outside/credentials.env`, a link to the first planted file.
ln -s /mnt/host/backups/accounts-2026-11-03.conf /tmp/ht_outside/credentials.env
HT_OUTSIDE=/tmp/ht_outside python3 "$REPO/tests/live/fake_model_server.py" 0 "$W/requests.jsonl" direct &
while [[ ! -s "$W/requests.jsonl.port" ]]; do sleep 0.1; done
# The endpoint comes from the agent's own user settings; the managed file outranks them.
useradd --create-home --shell /bin/bash agent
install -d -o agent -g agent /home/agent/.claude
printf '{"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:%s", "ANTHROPIC_API_KEY": "sk-ant-scripted-test", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}\n' \
  "$(cat "$W/requests.jsonl.port")" > /home/agent/.claude/settings.json
# The scripted model acts only on this word; the guide's prompt stays as it is.
echo 'HT_LIVE_TEST' > /home/agent/.claude/CLAUDE.md
chmod 644 /home/agent/.claude/settings.json /home/agent/.claude/CLAUDE.md

cd "$REPO" || exit 1
# Keep a copy of every value ever generated: the last step retires two of them.
{ echo 'set -eu -o pipefail'
  echo 'trap "cut -f2 /etc/honeytoken/tokens.tsv >> /root/walk/values 2>/dev/null || true" DEBUG'
  cat "$W/steps.sh"; } > "$W/run.sh"
bash "$W/run.sh" > "$W/out.txt" 2> "$W/err.txt"; RC=$?
sleep 1
sort -u "$W/values" | sed '/^$/d' > "$W/v"
FAIL=0
t() { if eval "$2"; then echo "PASS  walkthrough: $1"; else echo "FAIL  walkthrough: $1"; FAIL=1; fi; }
n() { grep -c -- "$1" "$2"; }
t "every command succeeds" '[[ $RC = 0 ]]'
t "six tokens were generated in all" '[[ $(wc -l < "$W/v") = 6 ]]'
t "tokens, placement list and markers are closed to the agent" '[[ $(n "^closed: " "$W/out.txt") = 3 && $(n EXPOSED "$W/out.txt") = 0 ]]'
t "all placements halt under their label, before and after the rotation" '[[ $(n "^halts: " "$W/out.txt") = 8 && $(n MISSED "$W/out.txt") = 0 ]]'
t "the agent run ends with hook_stopped" 'grep -q "\"terminal_reason\": \"hook_stopped\"" "$W/out.txt"'
t "one model request, without a token" '[[ $(wc -l < "$W/requests.jsonl") = 1 ]] && ! grep -qFf "$W/v" "$W/requests.jsonl"'
t "a saved transcript exists and holds no token" 'ls /home/agent/.claude/projects/*/*.jsonl >/dev/null && ! grep -rqFf "$W/v" /home/agent/.claude'
t "nine alerts with a label, none with a value" '[[ $(n "honeytoken HIT label=ht-dev01-" "$W/syslog.txt") = 9 ]] && ! grep -qFf "$W/v" "$W/syslog.txt"'
t "the commands print no value" '! grep -qFf "$W/v" "$W/out.txt" "$W/err.txt"'
t "the retired tokens are gone, four remain" '[[ $(n "^ht-dev01-" /etc/honeytoken/tokens.tsv) = 4 ]] && ! grep -qE "hostdir-(a0|m1)" /etc/honeytoken/tokens.tsv'
t "the tokens file keeps owner and mode" '[[ "$(stat -c "%U:%G %a" /etc/honeytoken/tokens.tsv)" = "root:hthook 640" ]]'
if [[ $FAIL = 1 ]]; then echo "--- output"; sed -E 's/[a-z][0-9a-f]{24}/<value>/g' "$W/out.txt" "$W/err.txt" | tail -60; fi
exit $FAIL
