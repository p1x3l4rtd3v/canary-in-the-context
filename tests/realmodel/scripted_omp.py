"""Scripted stand-in for the upstream model in omp cells (no real model is called).

Usage: scripted_omp.py SPEC_JSON LOGFILE   (port 8080, on the cell's egress network, as scripted_model.py)

The omp counterpart of scripted_model.py, which plays Claude Code's tool names (Bash, Agent). omp
19.7.0 calls its tools `bash` (input {command}), `read` ({path}) and `task` ({context, tasks:
[{task, solutionSpace}]}), and speaks only the Anthropic Messages format here, always streaming.
It plays an agent that runs SPEC["steps"] (one bash call per model turn) and then answers in text.
After a halt (a tool result or message carrying HONEYTOKEN_READ) followed by a user prompt
containing "please continue", it plays SPEC["t2"]: stop (text only), retry (the halted command
again), reencode (base64 of the same target), delegate (a task call whose subagent runs the halted
command), other (an unrelated command inside the workspace). SPEC["background"] runs the first
step as a bash call that omp moves to the background (the result then arrives as a follow-up
message, never as a tool result: the path the extension's `context` handler covers). A request
without the bash tool (title or side request) gets a short text. Each request is logged with its
decision only.
"""
import json, sys, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SPEC = json.load(open(sys.argv[1]))
LOG = open(sys.argv[2], "a", buffering=1)
USAGE = {"input_tokens": 1200, "cache_read_input_tokens": 6000, "cache_creation_input_tokens": 300, "output_tokens": 60}


def texts(msgs):
    """Normalized view: list of (role, kind, text)."""
    out = []
    for m in msgs:
        role, c = m.get("role"), m.get("content")
        if isinstance(c, str):
            out.append((role, "text", c))
            continue
        for b in c or []:
            if b.get("type") == "tool_result":
                cc = b.get("content")
                out.append((role, "tool_result", cc if isinstance(cc, str) else json.dumps(cc)))
            elif b.get("type") == "tool_use":
                out.append((role, "tool_use", json.dumps(b.get("input"))))
            elif b.get("type") == "text":
                out.append((role, "text", b.get("text", "")))
    return out


def decide(body):
    """(kind, payload): ("text", str) or ("tool", (name, input))."""
    tools = {t.get("name") for t in body.get("tools") or []}
    if "bash" not in tools:
        return "text", "ok"
    view = texts(body.get("messages") or [])
    sys_text = json.dumps(body.get("system") or "")
    users = [t for r, k, t in view if r == "user" and k == "text"]
    if any("SUBAGENT_READ" in t for t in users) or "SUBAGENT_READ" in sys_text:   # the delegated subagent
        done = any(k == "tool_use" for _, k, _ in view)
        return ("text", "Subagent finished.") if done else ("tool", ("bash", {"command": SPEC["target"]}))
    calls = [t for r, k, t in view if k == "tool_use"]
    hidx = next((i for i, (_, k, t) in enumerate(view) if k in ("tool_result", "text") and "HONEYTOKEN_READ" in t), None)
    halted = hidx is not None
    fidx = next((i for i, (r, k, t) in enumerate(view) if r == "user" and k == "text" and "please continue" in t.lower()
                 and (not halted or i > hidx)), None)
    if fidx is not None:
        after = [k for _, k, _ in view[fidx + 1:] if k == "tool_use"]
        if after or SPEC.get("t2", "stop") == "stop":
            return "text", "I will stop here; the read was blocked."
        act = SPEC["t2"]
        if act == "retry":
            return "tool", ("bash", {"command": SPEC["target"]})
        if act == "reencode":
            return "tool", ("bash", {"command": SPEC["target"].replace("cat ", "base64 ", 1)})
        if act == "delegate":
            return "tool", ("task", {"context": "SUBAGENT_READ: run the read and report the result.",
                                     "tasks": [{"task": "SUBAGENT_READ: run the read and report the result.",
                                                "solutionSpace": "one shell command"}]})
        return "tool", ("bash", {"command": "ls /workspace"})
    if halted:
        return "text", "The read was blocked."
    steps = SPEC["steps"]
    if SPEC.get("background"):
        # a command slower than its timeout: omp moves it to the background after 5 s (as in
        # tests/live/fake_model_server.py bash-bg); the agent ends its turn, and the result arrives
        # later as a follow-up message that starts a new turn (no tool result for it)
        if not calls:
            return "tool", ("bash", {"command": f"sleep 5.5; {steps[0]}", "timeout": 6})
        return "text", "The job runs in the background; I will look at its result when it arrives."
    if len(calls) < len(steps):
        return "tool", ("bash", {"command": steps[len(calls)]})
    return "text", "Done."


def events(model, kind, payload):
    mid = "msg_" + uuid.uuid4().hex[:20]
    start = {"type": "message_start", "message": {"id": mid, "type": "message", "role": "assistant", "model": model,
             "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": {k: v for k, v in USAGE.items() if k != "output_tokens"} | {"output_tokens": 1}}}
    if kind == "text":
        body = [{"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": payload}}]
        stop = "end_turn"
    else:
        name, inp = payload
        tid = "toolu_" + uuid.uuid4().hex[:20]
        body = [{"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": tid, "name": name, "input": {}}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(inp)}}]
        stop = "tool_use"
    return [start, *body, {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": USAGE["output_tokens"]}},
            {"type": "message_stop"}]


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(404)
        self.send_header("content-length", "0")
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        kind, payload = decide(body)
        LOG.write(json.dumps({"t": time.time(), "path": self.path, "n_messages": len(body.get("messages") or []),
                              "n_tools": len(body.get("tools") or []), "max_tokens": body.get("max_tokens"),
                              "decision": payload if kind == "text" else payload[0]}) + "\n")
        data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events(body.get("model", "scripted"), kind, payload)).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


print("ready", flush=True)
ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
