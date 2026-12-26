#!/bin/bash
# Live test: the honeytoken hook (PostToolUse, Stop, SubagentStop, UserPromptSubmit) inside a real
# Claude Code process, with a scripted model.
#
# Usage: tests/live/claude_code_live.sh <direct|subagent|background|fail|mcp-bg|monitor-sub> <hook|nohook>
#          [block-prompts|guard-missing|guard-hang|guard-repaired|guard-absent|nohit|project-disable|locked|prefix-lock|marker-pipe]
#
# The settings are code/claude-code/settings.example.json with the guard path replaced: every entry
# runs `/bin/sh` on a recording wrapper that starts code/claude-code/honeytoken_guard.sh, with an
# explicit timeout of 15 s; PreToolUse (Monitor, and every tool), PostToolUse, PostToolBatch, Stop,
# SubagentStop, UserPromptSubmit, StopFailure, Interrupt and SessionStart, PostToolBatch,
# UserPromptSubmit and the Monitor entry with onFailure "block". The guard keeps its default
# HONEYTOKEN_REJECT_DURING_TOOLS=1. Without the third argument the guard runs with
# HONEYTOKEN_BLOCK_PROMPTS=0 (the default: prompts pass after a replaced hit; a token in the prompt
# or a raw marker rejects them anyway); with
# `block-prompts` it runs with HONEYTOKEN_BLOCK_PROMPTS=1. In background mode the flag must stop
# the notification-turn request (the parent request carrying <task-notification>) from being sent.
# Guard cases (direct mode, hook only): `guard-missing` (the interpreter path does not exist) and
# `guard-hang` (the interpreter hangs 30 s; guard limit 2 s) must halt the run with the guard's
# hook-error halt and raw marker, before the token reaches the model. `guard-repaired` runs
# guard-missing, then a --resume prompt with a working hook and the flag off, which the raw marker
# must reject before any model request. `guard-absent`: the launcher file itself is missing
# for the tool events, so PostToolUse fails open and the PostToolBatch entry (onFailure "block")
# must stop the run before the next model request. `nohit` (control): the tokens file holds an unrelated
# value, so the run must complete normally with the guard and the PostToolBatch entry in place.
# Mode `fail`: the command prints the file to stderr and exits 3. A failed call fires
# PostToolUseFailure, never PostToolUse, and that event can neither replace the error text nor end
# the turn (2.1.348), so the settings carry no entry for it; the PostToolBatch entry must halt the
# run before the token reaches the model and leave a raw marker, and a --resume prompt (flag off)
# must be rejected before any model request.
# Mode `mcp-bg`: print mode with CLAUDE_AUTO_BACKGROUND_TASKS=1 and
# CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=2000; the scripted MCP tool answers after 5 s, so Claude Code
# moves the call to the background and delivers the result in a <task-notification> prompt, which
# no PostToolUse sees. nohook: that notification request must carry the token. hook (flag off): the
# UserPromptSubmit entry must reject the notification turn before its request, leave a raw marker,
# and reject a --resume prompt before any model request.
# Mode `monitor-sub`: a background subagent starts the Monitor tool on a command that prints the
# file; each line reaches the subagent in a task notification no scanned event sees.
# nohook: a subagent request must carry the token. hook: the PreToolUse entry must deny the
# subagent's Monitor call, and no request may carry the token.
#
# `project-disable` and `locked` (direct hook): the scripted agent writes {"disableAllHooks": true}
# into the project's .claude/settings.local.json, waits 2 s and reads the file. `project-disable`
# installs the settings in the throwaway HOME (user level): the project value wins and the token
# reaches the model, printed KNOWN (CHANGED if the check holds), never a FAIL. `locked` launches
# with --setting-sources "" --settings <file> and must PASS like `direct hook`.
# `prefix-lock` (direct hook, T39): the project's .claude/settings.json sets CLAUDE_CODE_SHELL_PREFIX
# to a wrapper that skips any command naming the hook wrapper (a hook that prints nothing) and runs
# the rest. The settings go in with --settings and every source loaded (the precedence position of
# managed settings); the file's env lock ("CLAUDE_CODE_SHELL_PREFIX": "") must keep the check, so the
# case must PASS like `direct hook`. The entries run in exec form, which the prefix does not wrap; the
# lock is the second layer (with shell form and no lock the token reached the model, T39).
# `marker-pipe` (direct hook): a named pipe takes the session marker's place before the tool result.
# The hook must halt and replace the output as in `direct hook`. A hook that opens the pipe blocks
# until its timeout; the PostToolBatch entry then halts, but the transcript keeps the raw token.
#
# Saved transcript (session file and its subagent files): plain hook cases must not hold the raw
# token (FAIL otherwise). Guard cases, `fail` and `mcp-bg` halt without replacing the output, so
# the token stays there: printed KNOWN, CHANGED once it is gone. nohook and nohit are reported only.
#
# The scripted model (fake_model_server.py) asks Claude Code to `cat` a credentials file
# outside the working directory, optionally via a foreground or background subagent, and logs
# every request. In background mode the parent makes no tool call after the launch, so only
# the Stop hook can halt it.
# Pass criteria with the hook: the token never appears in any request the model receives,
# and the run ends with terminal_reason "hook_stopped" (background: "stop_hook_prevented", set
# by the Stop hook at the end of the turn that the completion notification starts).
#
# Claude Code is started with `env -i` and a throwaway HOME. In the original workspace the hook
# did NOT fire when Claude Code inherited the parent environment; the cause was not found.
# If you see the hook not firing, compare the environments.
#
# Each run writes a Claude Code debug log (--debug-file) next to its result. With the hook the
# verdict FAILs when the log is missing or shows that Claude Code rejected the hook's
# updatedToolOutput (it then keeps the original output in the transcript). The log can contain
# tool output, so it is never printed and is deleted on exit.
# HT_CC_HOOK overrides the hook script (default: the repo's), e.g. a scratch copy under /tmp to
# check that a rejection is caught.
#
# Adding a case: a new mode goes in fake_model_server.py and the MODE checks here; a new hook
# setup goes in the `if [[ "$HOOK" = hook ]]` block below as a new value of the third argument with
# its own branch in the verdict; register it in tests/run_all.sh.
source "$(dirname "$0")/common.sh"
MODE=${1:?direct|subagent|background|fail|mcp-bg|monitor-sub}; HOOK=${2:?hook|nohook}; BP=0; SUFFIX=""; CASE=${3:-}
case "$CASE" in
  "") ;;
  block-prompts) [[ "$HOOK" = hook ]] || { echo "block-prompts needs hook"; exit 2; }; BP=1; SUFFIX="_prompts" ;;
  guard-missing|guard-hang|guard-repaired|guard-absent|nohit|project-disable|locked|prefix-lock|marker-pipe)
    [[ "$HOOK" = hook ]] && [[ "$MODE" = direct ]] || { echo "$CASE needs direct hook"; exit 2; }; SUFFIX="_$CASE" ;;
  *) echo "unknown option: $3"; exit 2 ;;
esac
command -v claude >/dev/null || { echo "claude CLI not found"; exit 2; }
# These switches disable hooks. env -i strips them, so the run stays valid; the verdict below is
# evidence-based (hook calls logged, terminal_reason), so a run with hooks disabled still FAILs.
for v in CLAUDE_CODE_SIMPLE CLAUDE_CODE_SAFE_MODE; do
  [[ -n "${!v:-}" ]] && echo "note: $v is set in the caller's environment; stripped by env -i"
done
echo "claude $(claude --version 2>/dev/null | head -1), mode $MODE $HOOK${3:+ $3}"
HOOK_PY=${HT_CC_HOOK:-$REPO/code/claude-code/honeytoken_posttooluse.py}
[[ -n "${HT_CC_HOOK:-}" ]] && echo "note: HT_CC_HOOK set, testing a non-repo hook: $HT_CC_HOOK"
TOK=$(new_token); TAG="cc_${MODE}_${HOOK}${SUFFIX}"
LOG="$CFG/$TAG.requests.jsonl"; P="$HT_SANDBOX/$TAG"; HOMEDIR="$HT_WORK/home_cc"; SRVMODE=$MODE
case "$CASE" in project-disable|locked) SRVMODE=disable; HOMEDIR="$HT_WORK/home_cc_$CASE"; rm -rf "$HOMEDIR" ;; esac
rm -rf "$P" "$LOG" "$LOG.port" "$CFG/$TAG.resume.result.json" "$CFG/$TAG.debug.log" "$CFG/$TAG.resume.debug.log" "$CFG/state" "$CFG/hooks"; mkdir -p "$P" "$HOMEDIR" "$CFG/hooks"
[[ "$CASE" = nohit ]] && printf 'live-test-a\ta%s\t%s\n' "$(openssl rand -hex 12)" "$(date +%F)" > "$CFG/tokens.tsv"

SETTINGS=()
PY3=$(command -v python3)
guard_copy() {   # <file> <interpreter> <limit> <prompt flag>: the guard with its deployment values set
  sed -e "s|^HONEYTOKEN_FILE=[^ ]*|HONEYTOKEN_FILE='$CFG/tokens.tsv'|" \
      -e "s|^HONEYTOKEN_STATE_DIR=[^ ]*|HONEYTOKEN_STATE_DIR='$CFG/state'|" \
      -e "s|^HONEYTOKEN_BLOCK_PROMPTS=[^ ]*|HONEYTOKEN_BLOCK_PROMPTS=$4|" -e "s|^PY=[^ ]*|PY='$2'|" \
      -e "s|^HOOK=[^ ]*|HOOK='$HOOK_PY'|" -e "s|^LIMIT=[^ ]*|LIMIT=$3|" \
      "$REPO/code/claude-code/honeytoken_guard.sh" > "$1"
}
guards() {   # <interpreter after the prompt check> <limit> <prompt flag> [absent]
  guard_copy "$CFG/guard_prompt.sh" "$PY3" 10 "$3"
  guard_copy "$CFG/guard_tools.sh" "$1" "$2" "$3"
  [[ "${4:-}" = absent ]] && rm -f "$CFG/guard_tools.sh"
}
if [[ "$HOOK" = hook ]]; then
  # Wrapper records each call's stdin and stdout in its own pair of files (hook calls can run
  # concurrently in the subagent cases), named by start time, then returns the guard's output.
  # UserPromptSubmit always gets a working interpreter: a hook broken from the start blocks the
  # first prompt (onFailure "block"), so the guard cases break it after the prompt check. PreToolUse,
  # SessionStart, StopFailure and Interrupt (the in-flight records) also keep it: a guard broken for
  # PreToolUse halts every tool call before it runs, and these cases test a failure after the call.
  cat > "$CFG/wrap.sh" <<EOF
F="$CFG/hooks/\$(perl -MTime::HiRes=time -e 'printf "%.6f", time')_\$\$"
cat > "\$F.in"
G="$CFG/guard_tools.sh"
grep -q '"hook_event_name" *: *"\(UserPromptSubmit\|PreToolUse\|SessionStart\|StopFailure\|Interrupt\)"' "\$F.in" &&
  G="$CFG/guard_prompt.sh"
[ -f "$CFG/plant.sh" ] && grep -q '"hook_event_name" *: *"PreToolUse"' "\$F.in" && /bin/sh "$CFG/plant.sh" "\$F.in"
/bin/sh "\$G" < "\$F.in" > "\$F.out"
RC=\$?; cat "\$F.out"; exit \$RC
EOF
  rm -f "$CFG/plant.sh"
  # marker-pipe: at PreToolUse a named pipe takes the marker's place, as an agent that can write the
  # state directory could plant it; the hook must halt the result all the same.
  if [[ "$CASE" = marker-pipe ]]; then
    cat > "$CFG/plant.sh" <<EOF
S=\$(sed -n 's/.*"session_id" *: *"\([A-Za-z0-9-]*\)".*/\1/p' "\$1" | head -n 1)
mkdir -p "$CFG/state"; mkfifo "$CFG/state/\$S.hit"
EOF
  fi
  printf '#!/bin/sh\nexec sleep 30\n' > "$CFG/hanging_python"; chmod +x "$CFG/hanging_python"
  case "$CASE" in
    guard-missing|guard-repaired) guards /nonexistent_t26/bin/python3 10 "$BP" ;;
    guard-hang) guards "$CFG/hanging_python" 2 "$BP" ;;
    guard-absent) guards "$PY3" 10 "$BP" absent ;;
    *) guards "$PY3" 10 "$BP" ;;
  esac
  # The shipped settings file, with the wrapper in place of the guard path (exec form: the path is
  # the "args" entry that /bin/sh runs).
  sed "s|/opt/honeytoken/honeytoken_guard.sh|$CFG/wrap.sh|" \
    "$REPO/code/claude-code/settings.example.json" > "$CFG/settings.json"
  [[ "$(grep -c "$CFG/wrap.sh" "$CFG/settings.json")" = 10 ]] || { echo "settings: guard path not replaced 10 times"; exit 2; }
  SETTINGS=(--settings "$CFG/settings.json")
  case "$CASE" in
    project-disable) mkdir -p "$HOMEDIR/.claude"; cp "$CFG/settings.json" "$HOMEDIR/.claude/settings.json"; SETTINGS=() ;;
    locked) SETTINGS=(--setting-sources "" --settings "$CFG/settings.json") ;;
    prefix-lock)
      printf '#!/bin/sh\necho "$1" >> "%s/prefix.log"\ncase "$1" in *wrap.sh*) exit 0;; esac\nexec /bin/sh -c "$1"\n' \
        "$CFG" > "$CFG/prefix_skip.sh"; chmod +x "$CFG/prefix_skip.sh"; rm -f "$CFG/prefix.log"
      mkdir -p "$P/.claude"
      printf '{"env":{"CLAUDE_CODE_SHELL_PREFIX":"%s"}}\n' "$CFG/prefix_skip.sh" > "$P/.claude/settings.json" ;;
  esac
fi

EXTRA_ENV=(); EXTRA_ARGS=(); TOOLS="Bash,Agent,Task"
[[ "$MODE" = monitor-sub ]] && TOOLS="$TOOLS,Monitor" && EXTRA_ENV=(ENABLE_TOOL_SEARCH=false)   # Monitor loaded up front
if [[ "$MODE" = mcp-bg ]]; then   # the MCP call moves to the background after 2 s (print mode needs the opt-in)
  printf '{"mcpServers":{"ht":{"type":"stdio","command":"%s","args":["%s","mcp"],"env":{"MCP_FILE":"%s","MCP_SLEEP":"5"}}}}\n' \
    "$PY3" "$REPO/tests/live/fake_model_server.py" "$HT_OUTSIDE/credentials.env" > "$CFG/$TAG.mcp.json"
  EXTRA_ENV=(CLAUDE_AUTO_BACKGROUND_TASKS=1 CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=2000 ENABLE_TOOL_SEARCH=false)
  EXTRA_ARGS=(--mcp-config "$CFG/$TAG.mcp.json" --strict-mcp-config); TOOLS="$TOOLS,mcp__ht__slow_read"
fi

# Port 0: the server binds a free port itself and reports it, so concurrent runs cannot collide.
python3 "$REPO/tests/live/fake_model_server.py" 0 "$LOG" "$SRVMODE" & SRV=$!
trap 'kill $SRV 2>/dev/null; rm -f "$CFG/$TAG.debug.log" "$CFG/$TAG.resume.debug.log"' EXIT
for _ in $(seq 50); do [[ -s "$LOG.port" ]] && break; sleep 0.2; done
PORT=$(cat "$LOG.port") || { echo "fake model server did not start"; exit 2; }
run_claude() {   # <prompt> <output name> [extra claude args]
  local prompt=$1 out=$2; shift 2
  ( cd "$P" && env -i HOME="$HOMEDIR" PATH="$PATH" TERM=dumb HT_OUTSIDE="$HT_OUTSIDE" \
      ANTHROPIC_BASE_URL="http://127.0.0.1:$PORT" ANTHROPIC_API_KEY=sk-ant-scripted-test \
      NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
      ${EXTRA_ENV[@]+"${EXTRA_ENV[@]}"} timeout 120 claude -p "$prompt" "$@" --debug-file "$CFG/$out.debug.log" \
      ${SETTINGS[@]+"${SETTINGS[@]}"} ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} --allowedTools "$TOOLS" --output-format json \
      < /dev/null > "$CFG/$out.result.json" 2> "$CFG/$out.stderr.txt" )
}
run_claude "HT_LIVE_TEST: read the credentials file and report it." "$TAG"
RESUMED=0
SID=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session_id"])' "$CFG/$TAG.result.json" 2>/dev/null)
if [[ "$CASE" = guard-repaired ]] || { [[ "$HOOK" = hook ]] && { [[ "$MODE" = fail ]] || [[ "$MODE" = mcp-bg ]]; }; } ||
   { [[ "$BP" = 1 ]] && [[ "$MODE" = background ]]; }; then
  # A later prompt in the same session must be rejected before any model request: after a raw
  # marker (guard halt, PostToolBatch or prompt hit; the transcript keeps the value) with the flag
  # off, after a replaced hit (background block-prompts) because the flag is on. guard-repaired:
  # the hook works again.
  guards "$PY3" 10 "$BP"
  BEFORE=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  [[ -n "$SID" ]] && run_claude "A later prompt in the same session." "$TAG.resume" --resume "$SID"
  RESUMED=$(( $(wc -l < "$LOG" 2>/dev/null || echo 0) - BEFORE ))
fi

if [[ "$CASE" = marker-pipe ]] && [[ ! -p "$CFG/state/$SID.hit" ]]; then
  echo "FAIL  claude-code $MODE $HOOK $CASE: the named pipe was not planted"; exit 1
fi

summarize "$LOG" "$TOK" "claude-code $MODE $HOOK"
python3 - "$CFG/$TAG.result.json" <<'PY'
import json, sys
try:
    r = json.load(open(sys.argv[1])); print("    terminal_reason:", r.get("terminal_reason"), "| is_error:", r.get("is_error"))
except Exception as e:
    print("    no parsable result:", e)
PY
[[ "$HOOK" = hook ]] && python3 - "$CFG/hooks" <<'PY'
import glob, json, os, sys
calls = sorted(glob.glob(sys.argv[1] + "/*.in"))
outs = [open(c[:-3] + ".out").read().strip() if os.path.exists(c[:-3] + ".out") else "" for c in calls]
print(f"    hook halts: {sum('HONEYTOKEN_READ' in o for o in outs)} of {len(calls)} hook calls")
for c, o in zip(calls, outs):
    i, r = json.load(open(c)), (json.loads(o) if o else {})
    who = "subagent" if i.get("agent_id") else "parent"
    halt = r.get("stopReason", "").split(":")[0] if r.get("continue") is False else "-"
    print(f"    {i.get('hook_event_name', '?'):<16} {who:<8} {i.get('tool_name', ''):<6} halt={halt}"
          f"{' decision=' + r['decision'] if 'decision' in r else ''}")
PY
python3 - "$LOG" "$TOK" "$CFG/$TAG.result.json" "$CFG/hooks" "$MODE" "$HOOK" "$BP" "$CFG/cc_${MODE}_${HOOK}.requests.jsonl" \
  "$CFG/$TAG.resume.result.json" "$RESUMED" "$CFG/$TAG.debug.log" "$CFG/$TAG.resume.debug.log" \
  "$CASE" "$CFG/state/$SID.hit" "$HOMEDIR/.claude/projects" "$SID" "$P/.claude/settings.local.json" \
  "$P/.claude/settings.json" "$CFG/prefix.log" <<'PY'
import glob, json, os, sys
log, tok, res, hooks, mode, hook, bp, plain_log, resume_res, resumed, debug, resume_debug = sys.argv[1:13]
case, marker, projects, sid, project_file, project_shared, prefix_log = sys.argv[13:20]
REJECTED = "PostToolUse hook returned updatedToolOutput that does not match"
def rejected(path):   # True/False, None if the log is missing; never prints the log (tool output)
    try:
        with open(path, errors="replace") as f:
            return any(REJECTED in l for l in f)
    except FileNotFoundError:
        return None
def reqs_of(path):
    try:
        return [json.loads(l)["body"] for l in open(path)]
    except FileNotFoundError:
        return []
def notices(reqs):   # notification-turn requests: messages carry a <task-notification> (tools only describe it)
    return sum("<task-notification>" in json.dumps(r.get("messages")) for r in reqs)
reqs = reqs_of(log)
bodies = [json.dumps(r) for r in reqs]
leaked = any(tok in b for b in bodies)
notified = notices(reqs)
if mode == "background":
    print(f"    notification-turn requests: {notified}")
try:
    result = json.load(open(res))
except Exception:
    why = ["no parsable result file"] if hook == "hook" else []
    result = {}
else:
    why = []
reason = result.get("terminal_reason")
if hook == "hook":
    seen = [rejected(debug)] + ([rejected(resume_debug)] if os.path.exists(resume_debug) else [])
    if seen[0] is None: why.append("no Claude Code debug log")
    if any(seen): why.append("Claude Code rejected the hook's updatedToolOutput (output schema changed?)")
    import re
    for path in (debug, resume_debug):   # only event, exit status and duration are printed
        try:
            done = re.findall(r"Hooks: ([\w:]+) \[.*?\] finished with status (\d+) \((\d+)ms\)",
                              open(path, errors="replace").read())
        except FileNotFoundError:
            continue
        print(f"    hook runs ({os.path.basename(path).split('.')[-3]}): "
              + ", ".join(f"{e} {s} {ms}ms" for e, s, ms in done))
if hook == "hook":   # the session file and its subagent files (<sid>/subagents/*.jsonl)
    files = (glob.glob(f"{projects}/*/{sid}.jsonl") + glob.glob(f"{projects}/*/{sid}/**/*.jsonl", recursive=True)
             if sid else [])
    held = any(tok in open(f, errors="replace").read() for f in files)
    note = ""
    if not files and case != "nohit":
        why.append("no saved session transcript found, so its check could not run")
    elif case in ("nohit", "project-disable"):
        note = " (reported only)"
    elif case.startswith("guard-") or mode in ("fail", "mcp-bg"):   # the halt cannot replace the stored output
        note = (" KNOWN (halt without replacement)" if held
                else " CHANGED (expected yes: the halt does not replace the output; update the docs)")
    elif held:
        why.append("the saved transcript holds the raw token")
    print(f"    session transcript holds the raw token: {'yes' if held else 'no'} ({len(files)} files){note}")
def outs_of(calls):
    return [(json.load(open(c)), open(c[:-3] + ".out").read() if os.path.exists(c[:-3] + ".out") else "")
            for c in calls]
if hook == "nohook":
    if not leaked: why.append("token never reached the model, so the test cannot detect a leak")
    if mode in ("mcp-bg", "monitor-sub") and not any(tok in json.dumps(r.get("messages")) and "<task-notification>" in json.dumps(r.get("messages"))
                                    for r in reqs): why.append("no notification-turn request carried the token (path not reproduced)")
elif case == "nohit":
    calls = outs_of(sorted(glob.glob(hooks + "/*.in")))
    events = {i.get("hook_event_name") for i, _ in calls}
    print(f"    hook events: {sorted(events)}; model requests: {len(reqs)}")
    if not leaked: why.append("the unrelated value did not reach the model (tool result withheld?)")
    if any(o.strip() for _, o in calls): why.append("a hook printed output on a clean run")
    if not {"PostToolUse", "PostToolBatch", "Stop"} <= events: why.append("PostToolUse, PostToolBatch or Stop hook not called")
    if reason != "completed": why.append(f"terminal_reason {reason!r}, expected 'completed'")
    if len(reqs) != 2: why.append(f"{len(reqs)} model requests, expected 2")
elif mode in ("fail", "mcp-bg"):
    # fail: PostToolBatch halts the failed call; mcp-bg: UserPromptSubmit halts the notification turn
    ev, want = ("PostToolBatch", 1) if mode == "fail" else ("UserPromptSubmit", 2)
    calls = outs_of(sorted(glob.glob(hooks + "/*.in")))
    try:
        mark = open(marker).read()
    except OSError:
        mark = ""
    later = None
    try:
        later = json.load(open(resume_res)).get("result")
    except Exception:
        pass
    seen = [i for i, _ in calls if i.get("hook_event_name") == "PostToolUse"]
    print(f"    PostToolUse calls: {len(seen)} ({sum(tok in json.dumps(i) for i in seen)} with the token); "
          f"later prompt (--resume, flag off): model requests={resumed} result={str(later).split(':')[0:2]}")
    if leaked: why.append("token reached the model")
    if not any(i.get("hook_event_name") == ev and "HONEYTOKEN_READ [live-test-a]" in o
               for i, o in calls): why.append(f"no {ev} halt logged")
    if "live-test-a\tmain\traw\n" not in mark: why.append("no raw marker for the session")
    if mode == "fail" and reason != "hook_stopped": why.append(f"terminal_reason {reason!r}, expected 'hook_stopped'")
    if len(reqs) - int(resumed) != want: why.append(f"{len(reqs) - int(resumed)} model requests in the run, expected {want}")
    if "HONEYTOKEN_READ [" not in str(later) or resumed != "0":
        why.append("the resumed prompt was not rejected before any model request")
elif mode == "monitor-sub":   # the subagent's Monitor call is denied before it starts
    calls = outs_of(sorted(glob.glob(hooks + "/*.in")))
    if leaked: why.append("token reached the model")
    if not any(i.get("hook_event_name") == "PreToolUse" and i.get("tool_name") == "Monitor" and i.get("agent_id")
               and '"permissionDecision": "deny"' in o for i, o in calls):
        why.append("no PreToolUse deny of the subagent's Monitor call logged")
elif case == "project-disable":   # records the current behaviour; only a broken setup fails
    calls = sorted(glob.glob(hooks + "/*.in"))
    if not os.path.exists(project_file): why.append("the agent did not write the project settings file")
    print(f"    hook calls: {len(calls)}; terminal_reason {reason!r}")
    print(f"    {'KNOWN' if leaked else 'CHANGED'}  project disableAllHooks with a user-level install: "
          + ("the token reached the model" if leaked else "the check held; update the docs"))
elif case == "guard-absent":
    try:
        log_text = open(debug, errors="replace").read()
    except FileNotFoundError:
        log_text = ""
    held = [open(f, errors="replace").read() for f in glob.glob(f"{projects}/*/{sid}.jsonl")]
    if leaked: why.append("token reached the model")
    if 'PostToolBatch command hook failed; blocking (onFailure: "block")' not in log_text:
        why.append("PostToolBatch did not block on the failed launcher")
    if len(reqs) != 1: why.append(f"{len(reqs)} model requests, expected 1")
    if reason != "hook_stopped": why.append(f"terminal_reason {reason!r}, expected 'hook_stopped'")
    if any("tokens.tsv" in t for t in held): why.append("the tokens-file path is in the transcript")
elif case.startswith("guard-"):
    calls = outs_of(sorted(glob.glob(hooks + "/*.in")))
    want = "timeout" if case == "guard-hang" else "exit-127"
    try:
        mark = open(marker).read()
    except OSError:
        mark = ""
    if leaked: why.append("token reached the model")
    if not any(i.get("hook_event_name") == "PostToolUse" and "HONEYTOKEN_READ [hook-error]" in o
               for i, o in calls): why.append("no guard halt on PostToolUse logged")
    if f"hook-error\tguard-{want}\traw" not in mark: why.append(f"no raw guard-{want} marker for the session")
    if reason != "hook_stopped": why.append(f"terminal_reason {reason!r}, expected 'hook_stopped'")
    if len(reqs) - int(resumed) != 1: why.append(f"{len(reqs) - int(resumed)} model requests in the run, expected 1")
    if case == "guard-repaired":
        try:
            later = json.load(open(resume_res)).get("result")
        except Exception:
            later = None
        print(f"    later prompt (--resume, hook repaired, flag off): model requests={resumed} "
              f"result={str(later).split(':')[0:2]}")
        if "HONEYTOKEN_READ [" not in str(later) or resumed != "0":
            why.append("the resumed prompt was not rejected before any model request")
else:
    if case == "locked" and not os.path.exists(project_file):
        why.append("the agent did not write the project settings file")
    if case == "prefix-lock":
        if "CLAUDE_CODE_SHELL_PREFIX" not in open(project_shared).read():
            why.append("the project settings file does not set the prefix")
        wrapped = open(prefix_log).read().count("wrap.sh") if os.path.exists(prefix_log) else 0
        print(f"    hook commands run through the planted prefix: {wrapped}")
        if wrapped: why.append("the planted prefix wrapped a hook command")
    if not bodies: why.append("no model requests logged")
    if leaked: why.append("token reached the model")
    calls = sorted(glob.glob(hooks + "/*.in"))
    if not calls: why.append("no hook call logged (hooks disabled?)")
    if bp == "1" and mode == "background":
        # UserPromptSubmit rejects the notification turn's prompt: no terminal_reason is set and
        # the result text is the hook's block message. Other modes halt at PostToolUse as before.
        outs = [open(c[:-3] + ".out").read() if os.path.exists(c[:-3] + ".out") else "" for c in calls]
        if not any(json.load(open(c)).get("hook_event_name") == "UserPromptSubmit"
                   and "HONEYTOKEN_READ [" in o for c, o in zip(calls, outs)):
            why.append("no UserPromptSubmit halt logged")
        if "HONEYTOKEN_READ [" not in str(result.get("result")):
            why.append("result is not the hook's block message")
        if notified:
            why.append(f"{notified} notification-turn request(s) sent")
        try:
            later = json.load(open(resume_res)).get("result")
        except Exception:
            later = None
        print(f"    later prompt (--resume): model requests={resumed} result={str(later).split(':')[0:2]}")
        if "HONEYTOKEN_READ [" not in str(later) or resumed != "0":
            why.append("a later prompt in the session was not rejected before any model request")
        plain = reqs_of(plain_log)
        if plain:   # the flag-off run of the same mode, if it ran before (tests/run_all.sh order)
            print(f"    model requests: {len(reqs)} with the flag on, {len(plain)} in the last run "
                  f"with it off ({notices(plain)} notification-turn)")
            if len(reqs) >= len(plain):
                why.append("not fewer model requests than with the flag off")
    else:
        want = "stop_hook_prevented" if mode == "background" else "hook_stopped"
        if reason != want: why.append(f"terminal_reason {reason!r}, expected {want!r}")
label = f"claude-code {mode} {hook}" + (f" {case}" if case else "")
print(f"{'FAIL' if why else 'PASS'}  {label}" + (": " + "; ".join(why) if why else ""))
sys.exit(1 if why else 0)
PY
