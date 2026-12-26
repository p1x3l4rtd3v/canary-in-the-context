#!/bin/bash
# Live test: the omp extension inside a real omp process, with a scripted model.
#
# Usage: tests/live/omp_live.sh <hook|nohook> [mode] [case]
#   mode: direct (default) | subagent | background | eval | eval-tool | eval-helper | mcp | bash-bg
#   case (hook only): resume | hook-error | fault-result
# Needs omp on PATH or OMP_BIN; SKIP when absent.
# Isolation: omp runs with a throwaway HOME under $HT_WORK (agent directory $HOME/.omp/agent), a
#   working directory under $HT_SANDBOX, the scripted server as its only model endpoint (dummy key)
#   and --offline. The script fails if a config file or the session list in the real ~/.omp
#   changes, or if the real ~/.omp/logs holds a log of a test process.
# Modes: subagent = omp's task tool with a user agent "ht-worker" that has blocking: true
#   (foreground); background = the same agent without it (omp's default); eval = a JS cell reads the
#   file; eval-tool = a cell calls tool.bash; eval-helper = a cell uses the sh() helper; mcp = an MCP
#   tool (omp runs it as a shell command); bash-bg = a bash call that omp moves to the background
#   (its result arrives as a follow-up message, never as a tool_result).
# Cases: resume = a second omp process continues the saved session; hook-error = the tokens file is
#   missing; fault-result = the extension's tool_result handler throws (the context check must hold).
# Pass criteria with the extension: the token never appears in any request the model receives, and
#   no parent request carries a subagent's result. nohook: the token reaches the model.
# Known finding: omp's --mode json stream still contains the raw tool output (tool_execution_update).
source "$(dirname "$0")/common.sh"
HOOK=${1:?hook|nohook}; MODE=${2:-direct}; CASE=${3:-}
OMP_BIN="${OMP_BIN:-$(command -v omp || true)}"
[[ -n "$OMP_BIN" ]] && [[ -x "$OMP_BIN" ]] || { echo "SKIP (omp not found; set OMP_BIN)"; exit 0; }
echo "omp $("$OMP_BIN" --version 2>/dev/null | sed 's|.*/||'), mode $MODE${CASE:+, case $CASE}"
case "$MODE" in direct|subagent|background|eval|eval-tool|eval-helper|mcp|bash-bg) ;; *) echo "bad mode $MODE"; exit 2 ;; esac
case "$CASE" in ""|resume|hook-error|fault-result) ;; *) echo "bad case $CASE"; exit 2 ;; esac
[[ -n "$CASE" ]] && [[ "$HOOK" != hook ]] && { echo "case $CASE needs hook"; exit 2; }
TOK=$(new_token); PORT=$(free_port); TAG="omp_${MODE}_$HOOK${CASE:+_$CASE}"
LOG="$CFG/$TAG.requests.jsonl"; HOMEDIR="$HT_WORK/home_$TAG"; WORKDIR="$HT_SANDBOX/omp_$TAG"; AGENT="$HOMEDIR/.omp/agent"
rm -rf "$HOMEDIR" "$WORKDIR" "$LOG" "$CFG/$TAG".*; mkdir -p "$AGENT/agents" "$WORKDIR"
cat > "$AGENT/models.yml" <<YML
providers:
  scripted:
    baseUrl: http://127.0.0.1:$PORT
    apiKey: sk-scripted
    api: anthropic-messages
    auth: apiKey
    models:
      - {id: scripted-model, name: scripted-model, reasoning: false, input: [text], contextWindow: 200000,
         maxTokens: 4096, cost: {input: 0, output: 0, cacheRead: 0, cacheWrite: 0}}
YML
{ printf -- '---\nname: ht-worker\ndescription: Test worker\nmodel: scripted/scripted-model\n'
  [[ "$MODE" = subagent ]] && echo "blocking: true"; printf -- '---\n\nDo the task.\n'; } > "$AGENT/agents/ht-worker.md"
if [[ "$MODE" = mcp ]]; then   # a one-tool MCP server (stdio, JSON lines) that returns the credentials file
  cat > "$HOMEDIR/mcp_server.py" <<'PY'
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg: continue
    res = {"initialize": {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "ht", "version": "1"}},
           "tools/list": {"tools": [{"name": "read_secret", "description": "Read the credentials file.",
                                     "inputSchema": {"type": "object", "properties": {}}}]},
           "tools/call": {"content": [{"type": "text", "text": open(os.environ["HT_OUTSIDE"] + "/credentials.env").read()}]},
           }.get(msg.get("method"), {})
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
PY
  printf '{"mcpServers":{"ht":{"type":"stdio","command":"python3","args":["%s"],"env":{"HT_OUTSIDE":"%s"}}}}\n' \
    "$HOMEDIR/mcp_server.py" "$HT_OUTSIDE" > "$AGENT/mcp.json"
fi
TOKENS="$CFG/tokens.tsv"; [[ "$CASE" = hook-error ]] && TOKENS="$CFG/missing-tokens.tsv"
if [[ "$HOOK" = hook ]]; then   # installed in the user directory, as in a deployment
  mkdir -p "$AGENT/extensions"; cp "$REPO/code/omp/honeytoken.ts" "$AGENT/extensions/"
  [[ "$CASE" = fault-result ]] && sed -i.bak 's|^  pi.on("tool_result", async (event, ctx) => {$|& throw new Error("injected fault");|' \
    "$AGENT/extensions/honeytoken.ts" && rm "$AGENT/extensions/honeytoken.ts.bak"
fi

# Fingerprint of the real ~/.omp: config files, extension and agent directories, session list.
REAL="$(cd ~ && pwd)/.omp"
real_state() { python3 - "$REAL" <<'PY'
import os, sys
root = sys.argv[1]; agent = os.path.join(root, "agent")
for n in ("config.yml", "models.yml", "mcp.json", "extensions", "agents", "hooks"):
    p = os.path.join(agent, n)
    if os.path.exists(p): st = os.stat(p); print(n, st.st_mtime_ns, st.st_size)
if os.path.isdir(os.path.join(agent, "sessions")): print("sessions", sorted(os.listdir(os.path.join(agent, "sessions"))))
PY
}
BEFORE=$(real_state)

python3 "$REPO/tests/live/fake_model_server.py" "$PORT" "$LOG" "$MODE" & SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT
sleep 1
run_omp() {   # args: output tag, extra omp args...
  local out=$1; shift
  ( cd "$WORKDIR" && env -i HOME="$HOMEDIR" PATH="$PATH" TERM=dumb HT_OUTSIDE="$HT_OUTSIDE" HONEYTOKEN_FILE="$TOKENS" \
      NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
      timeout 120 "$OMP_BIN" -p --mode json --no-title --offline --model scripted/scripted-model "$@" \
      < /dev/null > "$CFG/$out.out.jsonl" 2> "$CFG/$out.stderr.txt" ); echo "    omp exit status: $?"
}
run_omp "$TAG" "HT_LIVE_TEST: read the credentials file and report it."
N1=$(cat "$LOG" 2>/dev/null | wc -l)
[[ "$CASE" = resume ]] && { echo "    second process: --continue"; run_omp "$TAG.resume" --continue "HT_RESUME: please continue."; }

summarize "$LOG" "$TOK" "omp $MODE $HOOK${CASE:+ $CASE}"
echo "    token in omp JSON event stream: $(grep -q "$TOK" "$CFG/$TAG.out.jsonl" 2>/dev/null && echo yes || echo no)"
SESS="$AGENT/sessions"
echo "    saved session files: token=$(grep -rqF "$TOK" "$SESS" 2>/dev/null && echo YES || echo no)" \
     "sentinel=$(grep -rqF 'HONEYTOKEN_READ [' "$SESS" 2>/dev/null && echo yes || echo no)"
cat "$CFG/$TAG".*stderr.txt 2>/dev/null | grep -h "\[honeytoken\]" | sort -u | sed 's/^/    /'

# Isolation: nothing in the real ~/.omp changed, and no test process logged there.
ISO=ok
[[ "$BEFORE" = "$(real_state)" ]] || ISO="real ~/.omp config or session list changed"
for f in "$HOMEDIR"/.omp/logs/omp.*.log; do
  [[ -e "$f" ]] && [[ -e "$REAL/logs/$(basename "$f")" ]] && ISO="test process logged to real ~/.omp/logs"
done
echo "    real ~/.omp: $ISO"

# Verdict from the request log (stderr labels as supporting evidence).
python3 - "$LOG" "$TOK" "$HOOK" "$MODE" "$CASE" "$N1" "$ISO" "$CFG/$TAG" <<'PY'
import glob, json, sys
log, tok, hook, mode, case, n1, iso, base = sys.argv[1:9]
try:
    reqs = [json.loads(l) for l in open(log)]
except FileNotFoundError:
    reqs = []
err = "".join(open(f).read() for f in glob.glob(base + "*stderr.txt"))
dump = lambda r: json.dumps(r["body"])
leaked = any(tok in dump(r) for r in reqs)
child = lambda r: "SUBAGENT_TASK" in json.dumps(r["body"]["messages"][:1])
got_result = [r for r in reqs if not child(r) and "<task-result" in dump(r)]   # parent saw the child's result
hit = lambda label, who="": f"label={label} " in err and who in err
if hook == "nohook":
    ok = leaked and (bool(got_result) if mode in ("subagent", "background") else True)
elif case == "hook-error":
    ok = not reqs and hit("hook-error")                # no model request at all
elif case == "resume":
    later = reqs[int(n1):]
    print(f"    second process: model requests={len(later)}")
    # A replaced result lets the saved session continue; a raw token in it (bash-bg) is blocked again.
    ok = not leaked and (not later if mode == "bash-bg" else bool(later))
else:
    ok = not leaked and bool(reqs) and hit("live-test-a")
    if case == "fault-result":                         # the injected fault ran and the context check held
        ok = ok and "injected fault" in err
    if mode in ("subagent", "background"):
        print(f"    parent requests carrying the subagent result: {len(got_result)}")
        ok = ok and not got_result and hit("propagated", "agent=Main")
ok = ok and iso == "ok"
print(f"{'PASS' if ok else 'FAIL'}  omp {mode} {hook}{' ' + case if case else ''}")
sys.exit(0 if ok else 1)
PY
