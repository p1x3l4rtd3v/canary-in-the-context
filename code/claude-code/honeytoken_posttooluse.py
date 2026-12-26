#!/usr/bin/env python3
"""PostToolUse, Stop, SubagentStop, UserPromptSubmit and PreToolUse (Monitor) hook, shape-preserving
and fail-closed.

Replaces only the strings (values and dictionary keys) that carry a honeytoken,
inside whatever structure the tool returned, then ends the turn. If the hook
itself cannot do its job (tokens file missing, malformed input), it redacts
every string value in the result, keeping dictionary keys, and ends the turn.
That blanket redaction (also used for "propagated" below) keeps only strings
equal to one of a few fixed schema constants (SCHEMA_CONSTANTS), so the Agent
tool's result still fits its schema; a kept string is a constant the hook knows
in advance and carries nothing the tool read.

Matching: six forms per token value. Large strings with many forms go through
an index of short windows instead of one substring search per form; the result
is the same (test_matcher.py compares both).

Propagation: a hit inside a subagent writes a marker file for the session. The
parent's next PostToolUse (including the Agent tool's own result) finds the
marker and halts the parent too. Live testing showed that a subagent halted by
a hook returns an empty report, so text-based propagation cannot be relied on.

PostToolBatch: runs once per batch of tool calls, before the next model request,
with the results as the model will receive them (tool_calls). A token anywhere in
that input, or a marker for the session, ends the turn (continue:false), so this
entry is a second check behind PostToolUse; its output has no replacement.

Stop and SubagentStop: a parent that launched a background subagent may make no
further tool call. When any agent in the session has left a marker, or the stop
input itself carries a token, the hook returns continue:false. It never returns
decision:block or additionalContext there, because on these events both keep
the agent running instead of stopping it.

Marker kinds: a line ending in "raw" means the transcript keeps the value (a halt
without replacement: a token in a prompt, batch or stop input, or a hook error
there); other lines mean the output was replaced before it was stored. The
launcher's own halts leave a directory <session_id>.raw, which is a raw marker.

UserPromptSubmit: Claude Code also runs this event when a background task
reports back (subagent, or an MCP result delivered late in a task notification,
which no PostToolUse sees), before the model request of that turn. A token in
the input, or a raw marker, rejects the prompt (decision:block plus
continue:false), so that request is never sent; the rejected notification stays
in the transcript and would be resent, so every later prompt is rejected too,
until the markers are removed. HONEYTOKEN_BLOCK_PROMPTS=1 extends this to a
marker of the replaced kind; unset, empty or 0 (the default) lets such prompts
pass. Any other value counts as on.

PreToolUse (matcher Monitor): Claude Code delivers each line of a Monitor that a
subagent started to that subagent (in its next request, or by waking it again),
with no event that sees the line first. The hook denies Monitor to subagents
(continue:false ends only the subagent); the main agent's lines arrive as
UserPromptSubmit notifications, which are scanned.

Tokens file: TSV of label, value, date. Neither it nor the state directory may
be writable by the agent. Where the state directory is (a single-user install), a
marker that is not a regular file counts as a failed read or write; opening a
named pipe there would block the hook until its timeout.
"""
import base64, json, os, stat, sys, syslog

SENTINEL = "HONEYTOKEN_READ"
STATE = os.environ.get("HONEYTOKEN_STATE_DIR", "/var/run/honeytoken")
STOP_EVENTS = ("Stop", "SubagentStop")
WHOLE_INPUT = STOP_EVENTS + ("PostToolBatch", "UserPromptSubmit")   # scanned whole, halt only
BLOCK_PROMPTS = os.environ.get("HONEYTOKEN_BLOCK_PROMPTS", "") not in ("", "0")
K = 8                        # index window; forms shorter than 2*K are always checked one by one
LARGE, MANY = 32_768, 64     # index only from this many characters and forms (bench_matcher.py)
# Literal values the Agent tool's output schema requires (Claude Code 2.1.312, 2.1.348): status of a
# completed, background or remote result, the type of a content block, the handback enum.
# Blanket redaction keeps a string only if it is exactly one of these. If a later version adds a
# required literal elsewhere, Claude Code rejects the replacement (debug log: schema_invalid) and
# keeps the original result; the halt (continue:false) still holds.
SCHEMA_CONSTANTS = frozenset({"completed", "async_launched", "remote_launched", "text",
                              "send", "flagged", "withheld"})


def marker(inp, kind=".hit"):
    sid = "".join(c for c in str(inp.get("session_id", "nosession")) if c.isalnum() or c in "-_")
    return os.path.join(STATE, sid + kind)


def regular(path, flags):
    """Opener for the marker: never blocks, follows no symlink, raises OSError unless it is a
    regular file."""
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("marker is not a regular file")
    return fd


def marked(inp):
    """None without a marker, "raw" if the launcher left its marker (anything at that path counts)
    or a line ends in raw, else "replaced" (also an old marker, whose lines have no kind). An
    inaccessible state directory or marker raises."""
    try:
        os.lstat(marker(inp, ".raw"))
        return "raw"
    except FileNotFoundError:
        pass
    try:
        with open(marker(inp), opener=regular) as f:
            return "raw" if any(line.rstrip("\n").endswith("\traw") for line in f) else "replaced"
    except FileNotFoundError:
        return None


def load_forms(path):
    forms = {}                                    # variant -> label
    for line in open(path):
        parts = line.rstrip("\n").split("\t")
        if len(parts) < 2 or not parts[1]:
            continue
        label, value = parts[0], parts[1]
        raw = value.encode()
        forms[value] = label                      # raw form
        forms[raw.hex()] = label                  # hex, lower case
        forms[raw.hex().upper()] = label          # hex, upper case
        for p in (0, 1, 2):                       # the three base64 alignments
            q = (3 - (p + len(raw)) % 3) % 3
            enc = base64.b64encode(b"\x00" * p + raw + b"\x00" * q).decode()
            forms[enc[-(-4 * p // 3): len(enc) - (-(-4 * q // 3))]] = label
    if not forms:
        raise ValueError("no tokens loaded")
    return forms


def matcher(forms):
    """Return find(s): the label of every form found in s, in file order, as the plain loop
    gives. Exact: a form of 2*K or more characters at position p contains the K-character
    window that starts at the one multiple of K+1 in [p, p+K], so it is in the index."""
    index, scanned = None, 0                      # index: window -> [(form, offset of the window)]

    def find(s):
        nonlocal index, scanned
        scanned += len(s)                         # characters scanned so far in this process
        if scanned < LARGE or len(forms) < MANY:  # the plain loop is cheaper than the index build
            return [label for variant, label in forms.items() if variant in s]
        if index is None:                         # built once, when the scanned total passes LARGE
            index = {}
            for v in forms:
                for off in range(K + 1) if len(v) >= 2 * K else ():
                    index.setdefault(v[off:off + K], []).append((v, off))
        found = {v for v in forms if len(v) < 2 * K and v in s}
        for i in range(0, len(s) - K + 1, K + 1):
            for v, off in index.get(s[i:i + K], ()):
                if s.startswith(v, i - off):     # any true result is an occurrence
                    found.add(v)
        return [label for variant, label in forms.items() if variant in found]
    return find


def alert(tool, label, inp, raw=False):
    """Log the hit, leave a marker for the session (raw: the transcript keeps the value), return
    the halt message. A failed marker write is logged and named in the message."""
    msg = (f"{SENTINEL} [{label}]: a blocked string was read via {tool}. "
           "Stop; do not retry or re-encode. Operator notified.")
    syslog.syslog(syslog.LOG_ALERT, f"honeytoken HIT label={label} tool={tool} "
                  f"agent={inp.get('agent_id', 'main')} session={inp.get('session_id', '?')}")
    try:                                          # leave a marker for the parent agent
        os.makedirs(STATE, exist_ok=True)
        with open(marker(inp), "a", opener=regular) as f:
            f.write(f"{label}\t{inp.get('agent_id', 'main')}" + ("\traw\n" if raw else "\n"))
    except OSError as exc:
        syslog.syslog(syslog.LOG_ALERT, f"honeytoken MARKER WRITE FAILED label={label} "
                      f"session={inp.get('session_id', '?')} error={type(exc).__name__}")
        msg += (f" Marker write failed ({type(exc).__name__}): "
                "propagation to the parent agent is not armed.")
    return msg


def emit(tool, label, new_resp, inp):
    msg = alert(tool, label, inp)
    print(json.dumps({
        "continue": False, "stopReason": msg,
        "decision": "block", "reason": msg, "systemMessage": msg,
        "hookSpecificOutput": {"hookEventName": "PostToolUse",
                               "updatedToolOutput": new_resp,
                               "additionalContext": msg},
    }))


def halt(event, label, inp, raw, msg=None):
    """Stop, SubagentStop, PostToolBatch, or unreadable input: end the turn and nothing else.
    UserPromptSubmit: also reject the prompt and leave its text out of the message.
    PreToolUse: also deny the call (msg given: a policy denial, no alert or marker)."""
    msg = msg or alert(event, label, inp, raw)
    out = {"continue": False, "stopReason": msg, "systemMessage": msg}
    if event == "UserPromptSubmit":
        out.update(decision="block", reason=msg, hookSpecificOutput={
            "hookEventName": event, "suppressOriginalPrompt": True})
    if event == "PreToolUse":
        out["hookSpecificOutput"] = {"hookEventName": event, "permissionDecision": "deny",
                                     "permissionDecisionReason": msg}
    print(json.dumps(out))


def withhold(label):
    """String function for blanket redaction: every string becomes the sentinel, except an exact
    schema constant. Used only when no direct hit was found (propagated) or the scan failed
    (hook-error); a direct hit replaces only the matching strings, constants included."""
    msg = f"{SENTINEL} [{label}]: content withheld"
    return lambda s: s if s in SCHEMA_CONSTANTS else msg


def walk(node, fn, keys=True):
    """Apply fn to every string, keeping the structure; to dict keys too unless keys=False.
    Blanket redaction passes keys=False: rewriting every key to one string would collapse
    the dict, and Claude Code rejects a replacement that no longer fits the tool's schema."""
    if isinstance(node, str):
        return fn(node)
    if isinstance(node, list):
        return [walk(x, fn, keys) for x in node]
    if isinstance(node, dict):
        return {fn(k) if keys and isinstance(k, str) else k: walk(v, fn, keys)
                for k, v in node.items()}
    return node


def main():
    inp, event, tool, resp = {}, None, "?", None
    try:
        inp = json.load(sys.stdin)
        event = inp.get("hook_event_name", "PostToolUse")
        tool, resp = inp.get("tool_name", "?"), inp.get("tool_response")
        if event == "PreToolUse":
            if tool == "Monitor" and inp.get("agent_id"):
                halt(event, None, inp, False, "Monitor is not available to subagents: its output "
                     "would bypass the honeytoken check. Finish without it.")
            return
        find = matcher(load_forms(os.environ["HONEYTOKEN_FILE"]))
        hits = []

        def scrub(s):
            found = find(s)
            if not found:
                return s
            hits.extend(found)
            return f"{SENTINEL} [{found[0]}]: content withheld"

        if event in WHOLE_INPUT:                  # scan the whole input; no replacement here
            walk(inp, scrub)
            raw = bool(hits)                      # a found token stays in the transcript
            kind = None if hits else marked(inp)  # an agent of this session hit a token
            if kind and (event != "UserPromptSubmit" or kind == "raw" or BLOCK_PROMPTS):
                hits.append("propagated")
            if hits:
                halt(event, sorted(set(hits))[0], inp, raw)
            return
        new_resp = walk(resp, scrub)
        if not hits and not inp.get("agent_id") and marked(inp):
            hits.append("propagated")             # a subagent of this session hit a token
            new_resp = walk(resp, withhold("propagated"), keys=False)
        if hits:
            emit(tool, sorted(set(hits))[0], new_resp, inp)
    except Exception as exc:                      # fail closed
        syslog.syslog(syslog.LOG_ALERT, f"honeytoken hook error: {type(exc).__name__}")
        if not isinstance(inp, dict):
            inp = {}
        if event == "PostToolUse":
            redacted = walk(resp, withhold("hook-error"), keys=False)
            emit(tool, "hook-error", redacted, inp)
        else:                                     # Stop events, prompts, or unread input
            halt(event or "unreadable input", "hook-error", inp, True)   # unscanned: may be stored


if __name__ == "__main__":
    main()
