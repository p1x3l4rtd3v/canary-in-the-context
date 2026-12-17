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
# Settings: "command": "/bin/sh /opt/honeytoken/honeytoken_guard.sh" on every entry, with a
# "timeout" above LIMIT. The paths stay in this file, so a failure notice that Claude Code shows the
# model names only the command above. Launch with the settings file outside the agent's write access:
#   claude --setting-sources "" --settings /opt/honeytoken/settings.json
# No user, project or local settings file is then loaded (the agent can write those); the file's
# disableAllHooks:false and env entries lock the two hook switches on top.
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
PY=/usr/bin/python3                           # absolute path of the interpreter
HOOK=/opt/honeytoken/honeytoken_posttooluse.py
LIMIT=5                                       # seconds; below the settings "timeout" and below 10
export HONEYTOKEN_FILE HONEYTOKEN_STATE_DIR HONEYTOKEN_BLOCK_PROMPTS
PATH=/usr/bin:/bin; LC_ALL=C; export PATH LC_ALL; unset TMPDIR
MSG="HONEYTOKEN_READ [hook-error]: the honeytoken check did not run. Stop; operator notified."
D= PID= WD=
exec 2>/dev/null                              # job notices ("Killed") would only reach the debug log

cleanup() {
  [ -n "$WD" ] && kill "$WD" 2>/dev/null
  [ -n "$PID" ] && kill -9 "$PID" 2>/dev/null
  [ -n "$D" ] && rm -rf "$D"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

first() {   # first value of a top-level string field ($1) in the input; Claude Code writes it first
  grep -o "\"$1\" *: *\"[A-Za-z0-9_-]*\"" "$D/in" 2>/dev/null | head -n 1 | sed 's/.*"\([^"]*\)"$/\1/'
}

alert() {   # in the background, all output on /dev/null: a stuck syslog must not hold the halt
  logger -p user.alert "honeytoken $1" < /dev/null > /dev/null 2>&1 &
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
  printf 'hook-error\tguard-%s\traw\n' "$1" >> "$HONEYTOKEN_STATE_DIR/${sid:-nosession}.hit" 2>/dev/null ||
    alert "MARKER WRITE FAILED label=hook-error session=${sid:-?}"
  alert "GUARD HALT reason=$1 event=${ev:-?} session=${sid:-?}"
  exit 0
}

D=$(mktemp -d 2>/dev/null) || halt no-tempdir
cat > "$D/in" || halt no-input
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
