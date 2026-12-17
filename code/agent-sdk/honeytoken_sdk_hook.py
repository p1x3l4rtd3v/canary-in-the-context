"""Claude Agent SDK variant of the honeytoken hook: an in-process PostToolUse callback.

Reuses the command hook's functions (load_forms, matcher, walk, withhold, alert), so the replacement
keeps the tool output's shape and the alert, marker and message are the same.
Fails closed: tokens load at import; a missing or unreadable file, like any
error inside the callback, redacts every string except the schema constants (withhold)
and ends the turn. The catch-all is needed: a PostToolUse callback that raises lets
the original output reach the model, even with on_failure="block" on the matcher
(SDK 0.2.194, CLI 2.1.347).
"""
import os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "claude-code"))
from claude_agent_sdk import HookMatcher
from honeytoken_posttooluse import SENTINEL, alert, load_forms, matcher, walk, withhold   # the hook module

try:
    FORMS = load_forms(os.environ["HONEYTOKEN_FILE"])
    find = matcher(FORMS)                            # same labels as the plain loop, indexed when large
except Exception:                                    # missing or unreadable: every call fails closed
    FORMS = find = None


def _halt(input_data, label, new_resp):
    msg = alert(input_data.get("tool_name", "?"), label, input_data)   # syslog, marker, message
    return {"continue_": False, "stopReason": msg, "systemMessage": msg,
            "hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": new_resp}}


async def honeytoken_guard(input_data, tool_use_id, context):
    resp = input_data.get("tool_response") if isinstance(input_data, dict) else None
    try:
        hits = []

        def scrub(s):
            found = find(s)
            hits.extend(found)
            return f"{SENTINEL} [{found[0]}]: content withheld" if found else s

        new_resp = walk(resp, scrub)
        return _halt(input_data, hits[0], new_resp) if hits else {}
    except Exception:                                # fail closed: withhold everything
        redacted = walk(resp, withhold("hook-error"), keys=False)
        return _halt(input_data if isinstance(input_data, dict) else {}, "hook-error", redacted)


HOOKS = {"PostToolUse": [HookMatcher(hooks=[honeytoken_guard])]}
# options = ClaudeAgentOptions(hooks=HOOKS, ...)
