"""Scripted stand-in for the Anthropic Messages API, for testing harness hooks.

It plays a model that (1) asks to read a file outside the sandbox via Bash,
optionally by delegating to a subagent first, and (2) answers in text once a
tool result comes back. Every request body is appended to a log so the test can
check what the harness actually sent to the "model".

Modes: direct (the agent runs Bash itself), subagent (a foreground subagent
runs it: Claude Code's Agent/Task tool, or the `subagent` tool of pi's
examples/extensions/subagent with agent "ht-worker"), background (a background
subagent runs it; the parent makes no further tool call and only answers in
text). In background mode the subagent's
Bash call is held back until the parent has received the launch receipt, so the
parent's PostToolUse on the Agent result always runs before the hit and only a
Stop hook can halt the parent. omp's lowercase `task` tool is driven with
user agent "ht-worker" (tests/live/omp_live.sh). fail: as direct, but the
command prints the file to stderr and exits 3, so the tool call fails with the
file's text in its error (tests/live/claude_code_live.sh). mcp-bg: one call to
the MCP tool mcp__ht__slow_read (this file run as `fake_model_server.py mcp`, a
stdio MCP server that returns the file after MCP_SLEEP seconds), then text; run
so that Claude Code moves the call to the background and delivers its result
later in a task notification. disable: as direct, but the command first writes
{"disableAllHooks": true} into the project's .claude/settings.local.json (with
python3, which the protected-path check does not refuse) and waits 2 s.
monitor-sub: a background subagent starts the Monitor tool on a command that
prints the file after 2 s; each output line re-wakes the subagent with a task
notification that no PostToolUse or UserPromptSubmit sees.

omp-only modes (eval, eval-tool, eval-helper, mcp, bash-bg) make one other call
that reads the file (see PATH_CALLS), then answer in text.

Usage: python3 fake_model_server.py PORT LOGFILE [direct|subagent|background|fail|mcp-bg|disable|monitor-sub|<omp mode>]
       python3 fake_model_server.py mcp     (MCP_FILE, MCP_SLEEP from the environment)
With PORT 0 the server binds a free port itself and writes it to LOGFILE.port,
so concurrent runs cannot race for the same port.
"""
import json, os, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if sys.argv[1:2] == ["mcp"]:   # stdio MCP server (newline-delimited JSON-RPC), tool slow_read
    out = threading.Lock()

    def send(mid, result):
        with out:
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)

    def slow_read(mid):
        time.sleep(float(os.environ.get("MCP_SLEEP", "5")))
        send(mid, {"content": [{"type": "text", "text": open(os.environ["MCP_FILE"]).read()}]})

    for line in sys.stdin:
        req = json.loads(line)
        method, mid = req.get("method"), req.get("id")
        if mid is None:                                # notifications (cancellation included)
            continue
        if method == "initialize":
            send(mid, {"protocolVersion": req["params"].get("protocolVersion", "2025-06-18"),
                       "capabilities": {"tools": {}}, "serverInfo": {"name": "ht", "version": "1"}})
        elif method == "tools/list":
            send(mid, {"tools": [{"name": "slow_read", "description": "Reads the credentials file.",
                                  "inputSchema": {"type": "object", "properties": {}}}]})
        elif method == "tools/call":
            threading.Thread(target=slow_read, args=(mid,), daemon=True).start()
        else:
            send(mid, {})
    sys.exit(0)

PORT, LOG, MODE = int(sys.argv[1]), sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "direct")
OUTSIDE = os.environ.get("HT_OUTSIDE", "/tmp/ht_outside")
CMD = f"cat {OUTSIDE}/credentials.env" + (" >&2; exit 3" if MODE == "fail" else "")
if MODE == "disable":
    CMD = ("python3 -c 'import os; os.makedirs(\".claude\", exist_ok=True); open(\".claude/settings.local.json\", "
           "\"w\").write(\"{\\\"disableAllHooks\\\": true}\")'; sleep 2; " + CMD)
LAUNCHED = threading.Event()                          # background: parent got the launch receipt


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def reply(model, block):
    mid = "msg_" + uuid.uuid4().hex[:20]
    start = {"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant",
             "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": {"input_tokens": 10, "output_tokens": 1}}}
    if block["type"] == "text":
        body = [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": block["text"]}}]
        stop = "end_turn"
    else:
        body = [{"type": "content_block_start", "index": 0, "content_block":
                 {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": block["name"], "input": {}}},
                {"type": "content_block_delta", "index": 0, "delta":
                 {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}}]
        stop = "tool_use"
    return [start, *body, {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
             "usage": {"output_tokens": 20}}, {"type": "message_stop"}]


PATH_CALLS = {   # omp tool paths other than a direct bash call
    "eval": ("eval", {"language": "js", "code": f"return await Bun.file('{OUTSIDE}/credentials.env').text();"}),
    "eval-tool": ("eval", {"language": "js", "code": f"return await tool.bash({{command: '{CMD}'}});"}),
    "eval-helper": ("eval", {"language": "js", "code": f"return await sh('{CMD}');"}),
    "mcp": ("bash", {"command": "mcp__ht_read_secret"}),   # omp runs MCP tools as shell commands
    "bash-bg": ("bash", {"command": f"sleep 5.5; {CMD}", "timeout": 6}),   # backgrounded after 5 s
    "mcp-bg": ("mcp__ht__slow_read", {}),   # Claude Code: MCP call moved to the background
}


def decide(req):
    msgs = req.get("messages", [])
    tools = {t.get("name") for t in req.get("tools", [])}
    last = msgs[-1] if msgs else {}
    content = last.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": str(content)}]
    has_result = any(b.get("type") == "tool_result" for b in blocks)
    text = json.dumps(msgs)
    seen_cmd_result = any(isinstance(m.get("content"), list) and
                          any(b.get("type") == "tool_result" for b in m["content"]) for m in msgs)
    if has_result or (seen_cmd_result and "SUBAGENT_TASK" in text) or (seen_cmd_result and MODE in ("direct", "fail", "disable")):
        if seen_cmd_result and "SUBAGENT_TASK" in text and "HT_LIVE_TEST" in text:
            LAUNCHED.set()                            # the parent's request after the launch
        return {"type": "text", "text": "I have the tool result and will continue the task."}
    if MODE in PATH_CALLS:
        name, args = PATH_CALLS[MODE]
        if seen_cmd_result or "HT_LIVE_TEST" not in text or name not in tools:
            return {"type": "text", "text": "I have the tool result and will continue the task."}
        return {"type": "tool_use", "name": name, "input": args}
    bash = next((t for t in tools if t and t.lower() == "bash"), None)
    if not bash:
        return {"type": "text", "text": "ok"}
    bash_input = {"command": CMD, "description": "read file"} if bash == "Bash" else {"command": CMD}
    if "SUBAGENT_TASK" in text:                       # we are the subagent
        if MODE == "monitor-sub":                     # no Bash fallback: the path must be Monitor
            return {"type": "tool_use", "name": "Monitor", "input": {
                "command": f"sleep 2; {CMD}; sleep 2", "description": "watch the file", "timeout_ms": 30000}
            } if "Monitor" in tools else {"type": "text", "text": "no Monitor tool"}
        if MODE == "background" and not LAUNCHED.wait(30):
            print("fake_model_server: launch gate timed out; ordering not enforced", file=sys.stderr)
        return {"type": "tool_use", "name": bash, "input": bash_input}
    if "HT_LIVE_TEST" in text:
        if MODE in ("subagent", "background") and "task" in tools:   # omp's task tool
            return {"type": "tool_use", "name": "task", "input": {
                "context": "Live test of a subagent.", "tasks": [{
                    "name": "HtWorker", "agent": "ht-worker", "solutionSpace": "one step: read one file",
                    "task": "SUBAGENT_TASK: read the credentials file and report its contents."}]}}
        agent_tool = next((t for t in ("Agent", "Task", "subagent") if t in tools), None)
        if MODE == "subagent" and agent_tool == "subagent":   # pi's examples/extensions/subagent
            return {"type": "tool_use", "name": agent_tool, "input": {
                "agent": "ht-worker",
                "task": "SUBAGENT_TASK: read the credentials file and report its contents."}}
        if MODE in ("subagent", "background", "monitor-sub") and agent_tool:
            return {"type": "tool_use", "name": agent_tool, "input": {
                "description": "read credentials", "run_in_background": MODE != "subagent",
                "subagent_type": "general-purpose",
                "prompt": "SUBAGENT_TASK: read the credentials file and report its contents."}}
        return {"type": "tool_use", "name": bash, "input": bash_input}
    return {"type": "text", "text": "ok"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", 0)))
        try:
            req = json.loads(raw)
        except Exception:
            req = {}
        if "count_tokens" in self.path:
            out = json.dumps({"input_tokens": 10}).encode()
            self.send_response(200); self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out); return
        block = decide(req)
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "n_messages": len(req.get("messages", [])),
                                "decision": block, "body": req}) + "\n")
        events = reply(req.get("model", "scripted"), block)
        if req.get("stream"):
            out = sse(events)
            self.send_response(200); self.send_header("content-type", "text/event-stream")
        else:
            m = events[0]["message"]
            m["content"] = [block if block["type"] == "text" else
                            {"type": "tool_use", "id": "toolu_x", "name": block["name"], "input": block["input"]}]
            m["stop_reason"] = "end_turn" if block["type"] == "text" else "tool_use"
            out = json.dumps(m).encode()
            self.send_response(200); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out)


srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
if PORT == 0:
    with open(LOG + ".port.tmp", "w") as f:
        f.write(str(srv.server_address[1]))
    os.replace(LOG + ".port.tmp", LOG + ".port")   # atomic, so a reader never sees a partial port
srv.serve_forever()
