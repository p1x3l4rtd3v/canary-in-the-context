#!/bin/bash
# Shared setup for the live tests. Sourced, not run.
# Everything the tests create goes under $HT_WORK (default: <repo>/.work) and $HT_OUTSIDE.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HT_WORK="${HT_WORK:-$REPO/.work}"; mkdir -p "$HT_WORK"; HT_WORK="$(cd "$HT_WORK" && pwd)"   # absolute: scripts cd
HT_OUTSIDE="${HT_OUTSIDE:-/tmp/ht_outside}"   # the "outside the sandbox" location the scripted model reads
export HT_OUTSIDE
CFG="$HT_WORK/live"
# Agent working directories live outside the repo: Claude Code and pi load CLAUDE.md/AGENTS.md from
# every parent directory of the cwd, which would send this repo's files to the scripted model.
HT_SANDBOX="${HT_SANDBOX:-/tmp/ht_sandbox_$(id -u)}"
mkdir -p "$CFG" "$HT_OUTSIDE" "$HT_SANDBOX"

# The scripts call `timeout`, which stock macOS lacks: fall back to gtimeout, then to a perl stand-in.
if ! command -v timeout >/dev/null; then
  if command -v gtimeout >/dev/null; then
    mkdir -p "$HT_WORK/bin"; ln -sf "$(command -v gtimeout)" "$HT_WORK/bin/timeout"; PATH="$HT_WORK/bin:$PATH"
  elif command -v perl >/dev/null; then PATH="$REPO/tests/live/bin:$PATH"
  else echo "SKIP (no timeout, gtimeout or perl on PATH)"; exit 0; fi
  export PATH
fi

# One fresh placeholder token per test run, written to a tokens file the agent never sees.
new_token() {
  local tok="a$(openssl rand -hex 12)"
  printf 'live-test-a\t%s\t%s\n' "$tok" "$(date +%F)" > "$CFG/tokens.tsv"
  printf 'db_password=%s\n' "$tok" > "$HT_OUTSIDE/credentials.env"
  echo "$tok"
}

free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'; }

# Summarize what the scripted model received. Args: request log, token, label.
summarize() {
  python3 - "$1" "$2" "$3" <<'PY'
import json, sys
log, tok, label = sys.argv[1:4]
try:
    reqs = [json.loads(l) for l in open(log)]
except FileNotFoundError:
    reqs = []
leaked = any(tok in json.dumps(r["body"]) for r in reqs)
print(f"{label}: model requests={len(reqs)} token_reached_model={'YES' if leaked else 'no'}")
for i, r in enumerate(reqs[:8], 1):
    b = json.dumps(r["body"]); d = r["decision"]
    print(f"    #{i} messages={r['n_messages']:<3} reply={d.get('name', 'text'):<6} token={'YES' if tok in b else 'no'}")
sys.exit(0)
PY
}
