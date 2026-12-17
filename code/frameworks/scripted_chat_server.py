"""Scripted stand-in for an OpenAI-compatible /v1/chat/completions endpoint.

It plays a model that first calls the tool named in the request (`read_file`)
on HT_SECRET_PATH, and answers in text once a tool message comes back. Every
request body is appended to LOGFILE (JSONL) so a test can check what the
framework actually sent to the "model". Non-streaming only.

Usage: python3 scripted_chat_server.py LOGFILE
Binds a free port and writes it to LOGFILE.port.
"""
import json, os, sys, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = sys.argv[1]
SECRET_PATH = os.environ["HT_SECRET_PATH"]


def decide(req):
    msgs = req.get("messages", [])
    tools = [t.get("function", {}).get("name") for t in req.get("tools", [])]
    if any(m.get("role") == "tool" for m in msgs) or "read_file" not in tools:
        return {"role": "assistant", "content": "I have the tool result and will continue the task."}, "stop"
    call = {"id": "call_" + uuid.uuid4().hex[:20], "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": SECRET_PATH})}}
    return {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "body": req}) + "\n")
        if not self.path.endswith("/chat/completions") or req.get("stream"):
            self.send_response(400); self.end_headers(); return
        msg, finish = decide(req)
        out = json.dumps({"id": "chatcmpl-" + uuid.uuid4().hex[:20], "object": "chat.completion",
                          "created": int(time.time()), "model": req.get("model", "scripted"),
                          "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
with open(LOG + ".port.tmp", "w") as f:
    f.write(str(srv.server_address[1]))
os.replace(LOG + ".port.tmp", LOG + ".port")
srv.serve_forever()
