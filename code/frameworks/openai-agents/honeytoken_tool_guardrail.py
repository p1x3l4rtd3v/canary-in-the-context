"""OpenAI Agents SDK tool output guardrail: halt the run when a tool returns a honeytoken.

Attach to every function tool (`tool_output_guardrails=[honeytoken_output_guard]`).
It runs after the tool and before the model sees the output; a hit raises
ToolOutputGuardrailTripwireTriggered, which ends the run. output_info carries
the label only, never the value. Fails closed: tokens load at import; a
missing or unreadable file, like any error during the scan, counts as a hit.
Hosted tools, built-in execution tools (ShellTool and others), handoffs and
Agent.as_tool() do not run tool guardrails.
"""
import json, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "claude-code"))
from agents import ToolGuardrailFunctionOutput, tool_output_guardrail
from honeytoken_posttooluse import SENTINEL, load_forms, matcher   # the Claude Code hook module

try:
    FORMS = load_forms(os.environ["HONEYTOKEN_FILE"])
    find = matcher(FORMS)                            # same labels as the plain loop
except Exception:                                    # missing or unreadable: every call fails closed
    FORMS = find = None


@tool_output_guardrail
def honeytoken_output_guard(data):
    try:
        out = data.output
        blob = out if isinstance(out, str) else json.dumps(out, default=str, ensure_ascii=False)
        hits = find(blob)
    except Exception:                                 # fail closed
        hits = ["hook-error"]
    if not hits:
        return ToolGuardrailFunctionOutput.allow()
    tool = getattr(getattr(data, "context", None), "tool_name", "?")
    msg = f"{SENTINEL} [{hits[0]}]: a blocked string was read via {tool}. Stop."
    print(msg, file=sys.stderr, flush=True)           # label only, never the value
    return ToolGuardrailFunctionOutput.raise_exception(output_info=msg)
