"""Live test of the guardrail against a running LiteLLM proxy (mock model)."""
import base64, json, os, sys, urllib.request, urllib.error
# HT_GATEWAY_PORT: proxy port. HT_BLOCK_MARKER: text a denial must carry (the custom guardrail's
# sentinel by default; the pattern name for the built-in litellm_content_filter).
BASE = "http://127.0.0.1:" + os.environ.get("HT_GATEWAY_PORT", "4111")
KEY, T = "sk-test-master", "HT_EXAMPLE_PLACEHOLDER_9f3a"
MARKER = os.environ.get("HT_BLOCK_MARKER", "HONEYTOKEN_READ")
# HT_KNOWN_MISS: comma-separated case names expected to fail for this config; printed KNOWN while they
# fail and CHANGED once they pass (the pin is stale); neither counts as a failure, like raise-block in
# code/agent-sdk/test_agent_sdk.py.
KNOWN = set(filter(None, os.environ.get("HT_KNOWN_MISS", "").split(",")))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def post(path, body, stream=False):
    req = urllib.request.Request(BASE + path, json.dumps(body).encode(),
                                 {"content-type": "application/json", "authorization": "Bearer " + KEY,
                                  "x-api-key": KEY, "anthropic-version": "2023-06-01"})
    try:
        r = opener.open(req, timeout=60); return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

tool_call = {"role": "assistant", "content": None, "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"cmd\": \"ls\"}"}}]}
def chat(msgs, **kw): return post("/v1/chat/completions", {"model": "mock-model", "messages": msgs, **kw})
u = {"role": "user", "content": "list files"}
cases = [
  ("benign request", lambda: chat([u]), False),
  ("token in user message", lambda: chat([{"role": "user", "content": "x " + T}]), True),
  ("token in tool result (earlier turn)", lambda: chat([u, tool_call, {"role": "tool", "tool_call_id": "c1", "content": "a\n" + T}, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "continue"}]), True),
  ("token in system message", lambda: chat([{"role": "system", "content": T}, u]), True),
  ("token base64 in tool result", lambda: chat([u, tool_call, {"role": "tool", "tool_call_id": "c1", "content": base64.b64encode(("ab" + T + "c").encode()).decode()}]), True),
  ("token in tool result, streaming", lambda: chat([u, tool_call, {"role": "tool", "tool_call_id": "c1", "content": T}], stream=True), True),
  ("client sends guardrails: []", lambda: chat([{"role": "user", "content": T}], guardrails=[]), True),
  ("/v1/messages, token in tool_result", lambda: post("/v1/messages", {"model": "mock-model", "max_tokens": 50, "messages": [
      {"role": "user", "content": "list"}, {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "bash", "input": {}}]},
      {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "k " + T}]}]}), True),
  ("/v1/messages, benign", lambda: post("/v1/messages", {"model": "mock-model", "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]}), False),
  ("/v1/responses, token in input", lambda: post("/v1/responses", {"model": "mock-model", "input": "x " + T}), True),
]
fails = 0
for name, fn, expect_block in cases:
    status, body = fn()
    blocked = status >= 400 and MARKER in body
    model_called = "MODEL_WAS_CALLED" in body
    ok = blocked == expect_block and (not expect_block or not model_called) and T not in body
    verdict = ("CHANGED" if ok else "KNOWN") if name in KNOWN else "PASS" if ok else "FAIL"
    fails += verdict == "FAIL"
    print(f"{verdict:7s}  {name:38s} http={status} blocked={blocked} model_called={model_called} token_echoed={T in body}")
sys.exit(1 if fails else 0)
