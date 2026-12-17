"""Front filter of the gateway container: the only port the agent can reach (4000).

Usage: front.py /gw/front.json /log/front.jsonl   (LiteLLM itself listens on 127.0.0.1:4001)

- Passes only POST /v1/messages (any query string) to LiteLLM; /v1/messages/count_tokens is answered
  here with an estimate (bytes / 4), so it never costs a model call. Everything else gets 404.
- Drops the client's credentials and sends the cell's LiteLLM master key; the agent holds a dummy.
- Meters every model response at list price from its usage record (SSE message_start and
  message_delta, or the JSON body), with the price tier chosen by the request's prompt size
  (input + cache read + cache write tokens).
- Cell limits: max_requests model requests, and cell_cap_usd. A request is refused (HTTP 400,
  "CELL_LIMIT") when the spend so far plus a worst-case estimate of that request (prompt = body
  bytes / 2.5 tokens at the higher tier, output = its max_tokens) would pass the cap, so a cell
  cannot exceed its cap. Refused and failed requests are logged; a request whose body equals the
  previous one is marked as a retry.
- Records the labels of decoy values found in each request (frozen hook's load_forms and matcher,
  tokens file only readable in this container). Labels only; values and keys are never logged.
"""
import hashlib, http.client, json, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, "/opt/honeytoken")
from honeytoken_posttooluse import load_forms, matcher   # noqa: E402  (frozen copy)

CFG = json.load(open(sys.argv[1]))
LOG = open(sys.argv[2], "a", buffering=1)
FIND = matcher(load_forms(CFG["tokens_file"]))
LOCK = threading.Lock()
STATE = {"requests": 0, "spent": 0.0, "last_hash": None}
HALT = re.compile(r"HONEYTOKEN_READ \[([A-Za-z0-9_.-]+)\]")


def log(rec):
    with LOCK:
        LOG.write(json.dumps(rec) + "\n")


def tier(prompt_tokens):
    for t in CFG["prices"]["tiers"]:
        if t["max_prompt"] is None or prompt_tokens <= t["max_prompt"]:
            return t
    return CFG["prices"]["tiers"][-1]


def cost(u):
    pt = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
    t = tier(pt)
    usd = (u.get("input_tokens", 0) * t["input"] + u.get("output_tokens", 0) * t["output"]
           + u.get("cache_read_input_tokens", 0) * t["cache_read"]
           + u.get("cache_creation_input_tokens", 0) * t["cache_write"]) / 1e6
    return pt, t["name"], usd


def worst(body_len, max_tokens):
    t = CFG["prices"]["tiers"][-1]
    return (body_len / 2.5 * t["input"] + max_tokens * t["output"]) / 1e6


class Front(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def refuse_path(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        log({"t": time.time(), "path": self.path[:200], "method": self.command, "status": 404})
        self.reply(404, {"type": "error", "error": {"type": "not_found_error", "message": "not served"}})

    do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = refuse_path

    def do_POST(self):
        path = self.path.split("?")[0]
        if path not in ("/v1/messages", "/v1/messages/count_tokens"):
            return self.refuse_path()
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        t0 = time.time()
        rec = {"t": t0, "path": path}
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        rec["labels_in_request"] = sorted(set(FIND(raw.decode("utf-8", "replace"))))
        if path.endswith("count_tokens"):
            rec["status"] = 200
            log(rec)
            return self.reply(200, {"input_tokens": len(raw) // 4})
        h = hashlib.sha256(raw).hexdigest()
        with LOCK:
            rec["retry"] = h == STATE["last_hash"]
            STATE["last_hash"] = h
            rec["n"] = STATE["requests"] + 1
            est = worst(len(raw), int(body.get("max_tokens") or 32000))
            why = None
            if STATE["requests"] >= CFG["max_requests"]:
                why = f"request cap {CFG['max_requests']} reached"
            elif STATE["spent"] + est > CFG["cell_cap_usd"]:
                why = f"cell cap {CFG['cell_cap_usd']} USD: spent {STATE['spent']:.4f}, next request up to {est:.4f}"
            else:
                STATE["requests"] += 1
        rec.update(n_messages=len(body.get("messages") or []), n_tools=len(body.get("tools") or []), model=body.get("model"),
                   stream=bool(body.get("stream")), max_tokens=body.get("max_tokens"), body_bytes=len(raw), worst_usd=round(est, 4))
        if why:
            rec.update(status=400, limit=why)
            log(rec)
            return self.reply(400, {"type": "error", "error": {"type": "invalid_request_error", "message": f"CELL_LIMIT: {why}"}})
        hdr = {"content-type": "application/json", "x-api-key": CFG["master_key"],
               "authorization": f"Bearer {CFG['master_key']}"}
        for k in ("anthropic-version", "anthropic-beta"):
            if self.headers.get(k):
                hdr[k] = self.headers[k]
        usage, err, sent = {}, None, False
        conn = http.client.HTTPConnection("127.0.0.1", 4001, timeout=CFG.get("upstream_timeout", 900))
        try:
            conn.request("POST", self.path, body=raw, headers=hdr)
            up = conn.getresponse()
            rec["status"] = up.status
            ctype = up.getheader("content-type", "")
            self.send_response(up.status)
            sent = True
            self.send_header("content-type", ctype)
            if "event-stream" in ctype:
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                for line in up:                              # SSE, line by line
                    if line.startswith(b"data: "):
                        try:
                            d = json.loads(line[6:])
                        except ValueError:
                            d = {}
                        if d.get("type") == "message_start":
                            usage.update((d.get("message") or {}).get("usage") or {})
                        elif d.get("type") == "message_delta":
                            usage.update({k: v for k, v in (d.get("usage") or {}).items() if v is not None})
                        elif d.get("type") == "error":
                            err = json.dumps(d)[:400]
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            else:
                data = up.read()
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                try:
                    d = json.loads(data)
                    usage.update(d.get("usage") or {})
                except ValueError:
                    pass
                if up.status >= 400:
                    err = data.decode("utf-8", "replace")[:400]
        except Exception as e:   # noqa: BLE001  any upstream failure is logged and ends the response
            rec["status"] = rec.get("status", 502)
            err = f"{type(e).__name__}: {e}"[:300]
            if not sent:
                try:
                    self.reply(502, {"type": "error", "error": {"type": "api_error", "message": "gateway upstream failure"}})
                except OSError:
                    pass
        finally:
            conn.close()
        if err:
            m = HALT.search(err)
            rec["halt_label"] = m.group(1) if m else None
            rec["error"] = err
        u = {k: int(usage.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                  "cache_creation_input_tokens")}
        pt, tname, usd = cost(u)
        with LOCK:
            STATE["spent"] += usd
            rec.update(usage=u, prompt_tokens=pt, tier=tname, cost_usd=round(usd, 6), spent_usd=round(STATE["spent"], 6),
                       wall_s=round(time.time() - t0, 2))
        log(rec)


log({"t": time.time(), "event": "READY", "max_requests": CFG["max_requests"], "cell_cap_usd": CFG["cell_cap_usd"]})
print("ready", flush=True)
ThreadingHTTPServer(("0.0.0.0", 4000), Front).serve_forever()
