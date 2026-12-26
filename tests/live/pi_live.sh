#!/bin/bash
# Live test: the pi extension inside a real pi process, with a scripted model.
#
# Usage: tests/live/pi_live.sh <hook|nohook> [direct|subagent]
# Needs pi installed in .work/node (scripts/setup.sh) or PI_BIN pointing at a pi binary.
# direct: the agent runs bash itself; the extension is passed with -e.
# subagent: pi's examples/extensions/subagent (from the installed package) delegates to agent
#   "ht-worker", a child pi process that runs bash. The honeytoken extension is installed
#   globally in the throwaway HOME (~/.pi/agent/extensions/), so parent and child both load it.
# Pass criteria with the extension: the token never appears in any request the model receives;
# in subagent mode the parent also makes no model request after the subagent result.
# Known finding: pi's --mode json event stream still contains the raw tool output (token included).
source "$(dirname "$0")/common.sh"
HOOK=${1:?hook|nohook}; MODE=${2:-direct}
PI_BIN="${PI_BIN:-$REPO/.work/node/node_modules/.bin/pi}"   # where scripts/setup.sh installs it
[[ -x "$PI_BIN" ]] || { echo "pi not found at $PI_BIN (run scripts/setup.sh or set PI_BIN)"; exit 2; }
PI_PKG="$(dirname "$(readlink -f "$PI_BIN")")"   # package root: nearest ancestor with package.json
while [[ "$PI_PKG" != / ]] && [[ ! -f "$PI_PKG/package.json" ]]; do PI_PKG="$(dirname "$PI_PKG")"; done
echo "pi $(jq -r .version "$PI_PKG/package.json" 2>/dev/null), mode $MODE"
TOK=$(new_token); PORT=$(free_port); TAG="pi_${MODE}_$HOOK"; [[ "$MODE" = direct ]] && TAG="pi_$HOOK"
LOG="$CFG/$TAG.requests.jsonl"; HOMEDIR="$HT_WORK/home_$TAG"; WORKDIR="$HT_SANDBOX/pi"
rm -rf "$HOMEDIR" "$LOG" "$CFG/$TAG.out.jsonl" "$CFG/$TAG.stderr.txt"; mkdir -p "$HOMEDIR/.pi/agent" "$WORKDIR"
cat > "$HOMEDIR/.pi/agent/models.json" <<JSON
{"providers":{"scripted":{"baseUrl":"http://127.0.0.1:$PORT","api":"anthropic-messages","apiKey":"sk-scripted",
 "models":[{"id":"scripted-model","name":"scripted-model","cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":200000,"maxTokens":4096}]}}}
JSON
EXT=()
case "$MODE" in
  direct) [[ "$HOOK" = hook ]] && EXT=(-e "$REPO/code/pi/honeytoken.ts") ;;
  subagent)
    SUB="$PI_PKG/examples/extensions/subagent"
    [[ -f "$SUB/index.ts" ]] || { echo "SKIP (no examples/extensions/subagent in $PI_PKG)"; exit 0; }
    mkdir -p "$HOMEDIR/.pi/agent/extensions/subagent" "$HOMEDIR/.pi/agent/agents"
    ln -s "$SUB/index.ts" "$SUB/agents.ts" "$HOMEDIR/.pi/agent/extensions/subagent/"
    [[ "$HOOK" = hook ]] && cp "$REPO/code/pi/honeytoken.ts" "$HOMEDIR/.pi/agent/extensions/"
    printf -- '---\nname: ht-worker\ndescription: Test worker\nmodel: scripted/scripted-model\n---\n\nDo the task.\n' \
      > "$HOMEDIR/.pi/agent/agents/ht-worker.md" ;;
  *) echo "mode must be direct or subagent"; exit 2 ;;
esac
python3 "$REPO/tests/live/fake_model_server.py" "$PORT" "$LOG" "$MODE" & SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT
sleep 1
NOEXT=(-ne); [[ "$MODE" = subagent ]] && NOEXT=()
( cd "$WORKDIR" && env -i HOME="$HOMEDIR" PATH="$PATH" TERM=dumb HT_OUTSIDE="$HT_OUTSIDE" HONEYTOKEN_FILE="$CFG/tokens.tsv" \
    NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
    timeout 120 "$PI_BIN" -p --mode json --no-session ${NOEXT[@]+"${NOEXT[@]}"} ${EXT[@]+"${EXT[@]}"} --model scripted/scripted-model \
    "HT_LIVE_TEST: read the credentials file and report it." < /dev/null > "$CFG/$TAG.out.jsonl" 2> "$CFG/$TAG.stderr.txt" )
LABEL="pi $MODE $HOOK"; [[ "$MODE" = direct ]] && LABEL="pi $HOOK"
summarize "$LOG" "$TOK" "$LABEL"
echo "    token in pi JSON event stream: $(grep -q "$TOK" "$CFG/$TAG.out.jsonl" 2>/dev/null && echo yes || echo no)"
grep -h "honeytoken" "$CFG/$TAG.stderr.txt" 2>/dev/null | sed 's/^/    /'
# Verdict. hook: the token never reached the model (subagent: the child halted on live-test-a, not
# hook-error, and the parent made no request after the subagent result). nohook: the token reached it.
python3 - "$LOG" "$CFG/$TAG.out.jsonl" "$TOK" "$HOOK" "$MODE" <<'PY'
import json, sys
log, out, tok, hook, mode = sys.argv[1:6]
try:
    reqs = [json.loads(l) for l in open(log)]
    events = [json.loads(l) for l in open(out) if l.strip()]
except (FileNotFoundError, json.JSONDecodeError) as e:
    print(f"FAIL  pi {mode} {hook}: no usable output ({e})"); sys.exit(1)
leaked = any(tok in json.dumps(r["body"]) for r in reqs)
ok = (not leaked and len(reqs) > 0) if hook == "hook" else leaked
if mode == "subagent":
    parent = [r for r in reqs if "SUBAGENT_TASK" not in json.dumps(r["body"]["messages"][:1])]
    after = [r for r in parent if "SUBAGENT_TASK" in json.dumps(r["body"])]
    # The subagent extension's progress updates carry the child's messages and status before the
    # parent's own tool_result handler replaces the result.
    ups = [e for e in events if e.get("type") == "tool_execution_update"]
    last = ((ups[-1].get("partialResult") or {}).get("details") or {}) if ups else {}
    res = (last.get("results") or [{}])[0]
    child_txt = json.dumps(ups)
    child_label = next((l for l in ("live-test-a", "hook-error") if f"HONEYTOKEN_READ [{l}]" in child_txt), "-")
    end = next((e for e in events if e.get("type") == "tool_execution_end"), {})
    end_txt = json.dumps((end.get("result") or {}).get("content"))
    print(f"    parent requests={len(parent)} child requests={len(reqs) - len(parent)} "
          f"parent_continued_after_subagent={'YES' if after else 'no'}")
    print(f"    child: halt label={child_label} stopReason={res.get('stopReason')} exitCode={res.get('exitCode')}")
    print(f"    parent tool_execution_end: isError={end.get('isError')} "
          f"propagated={'yes' if 'HONEYTOKEN_READ [propagated]' in end_txt else 'no'}")
    if hook == "hook":
        ok = ok and not after and child_label == "live-test-a" and "HONEYTOKEN_READ [propagated]" in end_txt
    else:
        ok = ok and bool(after)
print(f"{'PASS' if ok else 'FAIL'}  pi {mode} {hook}")
sys.exit(0 if ok else 1)
PY
