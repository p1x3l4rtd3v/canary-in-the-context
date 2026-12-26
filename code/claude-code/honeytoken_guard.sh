#!/bin/sh
# Fail-closed launcher for honeytoken_posttooluse.py (POSIX sh; needs mktemp, sleep, kill, grep, sed,
# wc and logger). Claude Code passes the raw tool output to the model when a PostToolUse hook cannot
# start, fails or times out, onFailure "block" included, and ignores onFailure on Stop. This launcher
# runs the hook with the event input and an internal time limit. It passes the hook's output through
# unchanged when the hook exits 0 and prints nothing or one JSON object on one line. In every other
# case (interpreter or script missing, abnormal exit, garbage output, limit reached) it prints a halt
# for the event itself, leaves a raw session marker (the unchecked input stays in the transcript, so
# every later prompt of the session is rejected), and sends a syslog alert.
#
# Settings: "command": "/bin/sh", "args": ["/opt/honeytoken/honeytoken_guard.sh"] on every entry
# (exec form: no shell runs it, so variables that change how shell-form hook commands start, such as
# CLAUDE_CODE_SHELL_PREFIX, do not apply), with a "timeout" above LIMIT. The paths stay in this file,
# so a failure notice that Claude Code shows the model names only the command above. Launch with
# the settings file outside the agent's write access:
#   claude --setting-sources "" --settings /opt/honeytoken/settings.json
# No user, project or local settings file is then loaded (the agent can write those); the file's
# disableAllHooks:false and env entries lock the two hook switches and, as a second layer, the
# shell-form command prefix on top.
#
# Deployment values: edit them here. They are assigned, never read from the environment: ordinary
# "env" entries of any settings file, a project's .claude/settings.local.json included, reach every
# hook process (project files cannot set CLAUDE_CODE_SIMPLE, CLAUDE_CODE_SAFE_MODE or
# CLAUDE_CONFIG_DIR), so environment defaults would let the agent point the check at an empty file.
# For the same reason PATH and TMPDIR are fixed and Python runs in isolated mode (-I: PYTHONPATH,
# PYTHONSTARTUP and the user site directory are ignored).
HONEYTOKEN_FILE=/etc/honeytoken/tokens.tsv
HONEYTOKEN_STATE_DIR=/var/run/honeytoken
HONEYTOKEN_BLOCK_PROMPTS=0                    # 1: also reject prompts after a replaced hit
HONEYTOKEN_REJECT_DURING_TOOLS=1              # 1: reject prompts sent while a main-agent tool call runs
PY=/usr/bin/python3                           # absolute path of the interpreter
HOOK=/opt/honeytoken/honeytoken_posttooluse.py
LIMIT=5                                       # seconds; below the settings "timeout" and below 10
export HONEYTOKEN_FILE HONEYTOKEN_STATE_DIR HONEYTOKEN_BLOCK_PROMPTS
PATH=/usr/bin:/bin; LC_ALL=C; export PATH LC_ALL; unset TMPDIR
MSG="HONEYTOKEN_READ [hook-error]: the honeytoken check did not run. Stop; operator notified."
D= PID= WD= PEND=
exec 2>/dev/null                              # job notices ("Killed") would only reach the debug log

cleanup() {
  [ -n "$WD" ] && kill "$WD" 2>/dev/null
  [ -n "$PID" ] && kill -9 "$PID" 2>/dev/null
  [ -n "$D" ] && rm -rf "$D"
  [ -n "$PEND" ] && drop "$PEND"
}
drop() { rmdir "$1" 2>/dev/null || rm -f "$1"; }   # a pending entry, or whatever sits in its place
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

first() {   # first value of a top-level string field ($1) in the input; Claude Code writes it first
  grep -o "\"$1\" *: *\"[A-Za-z0-9_-]*\"" "$D/in" 2>/dev/null | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/'
}

alert() {   # in the background, all output on /dev/null: a stuck syslog must not hold the halt
  logger -p user.alert "honeytoken $1" < /dev/null > /dev/null 2>&1 &
}

mark() {    # $1: reason. Append the raw marker line; fails unless the marker is a regular file.
  # Where the agent can write the state directory, it can plant a named pipe there, and opening one
  # blocks until Claude Code's timeout: PostToolUse then passes the raw output on, and only the
  # PostToolBatch entry's onFailure halts. The write also runs under a 1 s limit, for a pipe that is
  # swapped in after the check.
  f="$HONEYTOKEN_STATE_DIR/${sid:-nosession}.hit"
  [ -L "$f" ] && return 1
  [ ! -e "$f" ] || [ -f "$f" ] || return 1
  printf 'hook-error\tguard-%s\traw\n' "$1" >> "$f" &
  W=$!
  (
    trap 'kill "$S" 2>/dev/null; exit 0' TERM
    sleep 1 & S=$!
    wait "$S" && kill -9 "$W"
  ) > /dev/null 2>&1 &
  T=$!
  wait "$W"; r=$?
  kill "$T"
  return "$r"
}

halt() {    # $1: reason. The event decides the shape; Stop events take continue:false only.
  ev= sid=
  [ -n "$D" ] && ev=$(first hook_event_name) && sid=$(first session_id)
  case $ev in
    Stop|SubagentStop|"")
      printf '{"continue":false,"stopReason":"%s","systemMessage":"%s"}\n' "$MSG" "$MSG" ;;
    UserPromptSubmit)
      printf '{"continue":false,"stopReason":"%s","systemMessage":"%s","decision":"block","reason":"%s",%s}\n' \
        "$MSG" "$MSG" "$MSG" '"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","suppressOriginalPrompt":true}' ;;
    *)
      printf '{"continue":false,"stopReason":"%s","systemMessage":"%s","decision":"block","reason":"%s"}\n' \
        "$MSG" "$MSG" "$MSG" ;;
  esac
  # Raw marker: the unchecked input, a rejected prompt included, stays in the transcript.
  mkdir -p "$HONEYTOKEN_STATE_DIR" 2>/dev/null
  mark "$1" || alert "MARKER WRITE FAILED label=hook-error session=${sid:-?}"
  alert "GUARD HALT reason=$1 event=${ev:-?} session=${sid:-?}"
  exit 0
}

D=$(mktemp -d 2>/dev/null) || halt no-tempdir
cat > "$D/in" || halt no-input
# Send-now can queue a prompt whose check runs while a tool check of the session still runs; a halt
# that lands after it would leave that prompt's request with the raw tool output. Tool checks hold a
# pending file named by their pid; the prompt check waits for the session's files (owner alive, at
# most LIMIT+1 s, then it halts), and removes a file whose owner is gone (Claude Code cancelled that
# hook, and then drops the tool output, T39). The hook then sees the marker a halt has written. An
# unwritable state directory leaves no pending file (the hook cannot write a marker there either).
# The files sit in a per-session directory the launcher creates itself, so the prompt check can list
# them when the state directory is not listable for the agent's user (mode 753, T41). Each entry is a
# directory: mkdir cannot block on a named pipe planted under this pid, as opening a file would.
sid=$(first session_id); P="$HONEYTOKEN_STATE_DIR/${sid:-nosession}.pending"
# HONEYTOKEN_REJECT_DURING_TOOLS (on by default; needs the PreToolUse "*", StopFailure, Interrupt and
# SessionStart entries of settings.example.json, Claude Code 2.1.335 or later): a prompt sent while a
# main-agent tool call runs (Enter or send-now) is checked before that call's result exists, so a
# halt that cannot replace the output (failed call, guard failure) would leave the raw output in the
# prompt's request. PreToolUse records each main-agent call in <sid>.inflight; PostToolUse removes
# the call's record after taking its pending file; PostToolBatch (after taking its pending file),
# Stop, StopFailure, Interrupt and SessionStart remove all of the session's. A failed call keeps its
# record through PostToolUseFailure until PostToolBatch, whose halt is the only one it gets. A
# prompt that finds a record is rejected with a plain message (no marker, the session goes on).
# Cost: no typing ahead while a tool call runs. Set it to 0 to allow it.
I="$HONEYTOKEN_STATE_DIR/${sid:-nosession}.inflight" EV=$(first hook_event_name)
case $HONEYTOKEN_REJECT_DURING_TOOLS in ''|0) I= ;; esac
case $EV in
  PostToolUse|PostToolBatch) mkdir -p "$P" 2>/dev/null; PEND="$P/$$"; drop "$PEND"; mkdir "$PEND" || PEND= ;;
  UserPromptSubmit) n=0
    for f in ${I:+"$I"/*}; do
      [ -e "$f" ] || continue
      printf '%s\n' '{"decision": "block", "reason": "A tool call is still running. Send your message again when it has finished."}'
      exit 0
    done
    while :; do
      busy=
      for f in "$P"/*; do
        [ -e "$f" ] || continue
        if kill -0 "${f##*/}" 2>/dev/null; then busy=1; else drop "$f"; fi
      done
      [ -z "$busy" ] && break
      [ "$n" -ge $(( (LIMIT + 1) * 5 )) ] && halt pending-wait
      sleep 0.2; n=$((n + 1))
    done ;;
esac
if [ -n "$I" ]; then
  t=$(first tool_use_id); a=$(first agent_id)
  case $EV in
    PreToolUse) [ -z "$a" ] && [ -n "$t" ] && mkdir -p "$I" 2>/dev/null && : > "$I/$t" ;;
    PostToolUse) [ -n "$t" ] && rm -f "$I/$t" ;;
    PostToolBatch|Stop|StopFailure|Interrupt|SessionStart) [ -z "$a" ] && rm -f "$I"/* ;;
  esac
fi
case $EV in PostToolUseFailure|StopFailure|Interrupt|SessionStart) exit 0 ;; esac   # nothing to check
"$PY" -I "$HOOK" < "$D/in" > "$D/out" 2>/dev/null &
PID=$!
(   # watchdog: its own sleep is killed with it, so nothing outlives the launcher
  trap 'kill "$S" 2>/dev/null; exit 0' TERM
  sleep "$LIMIT" & S=$!
  wait "$S" && : > "$D/timeout" && kill -9 "$PID"
) > /dev/null 2>&1 &
WD=$!
wait "$PID"; RC=$?
PID=
[ -e "$D/timeout" ] && halt timeout
[ "$RC" -eq 0 ] || halt "exit-$RC"
if [ -s "$D/out" ]; then
  # The hook prints nothing or one json.dumps line, which always starts with its halt fields.
  [ $(wc -l < "$D/out") -eq 1 ] && grep -q '^{"continue": false, "stopReason": ".*}$' "$D/out" || halt bad-output
  cat "$D/out"
fi
