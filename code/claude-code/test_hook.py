"""Synthetic test suite for honeytoken_posttooluse.py and honeytoken_guard.sh. Run: python3 test_hook.py"""
import base64, glob, json, os, re, shutil, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
T = "HT_EXAMPLE_PLACEHOLDER_9f3a"
tf = tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False)
STATE = tempfile.mkdtemp()
tf.write(f"billing-k8s\t{T}\t2026-12-15\n"); tf.close()


N = [0]
def run(case, token_file=tf.name, state=STATE, flag=None):
    N[0] += 1
    if isinstance(case, dict):
        case.setdefault("session_id", f"s{N[0]}")   # fresh session per case
    env = {k: v for k, v in os.environ.items() if k != "HONEYTOKEN_BLOCK_PROMPTS"}
    if flag is not None:
        env["HONEYTOKEN_BLOCK_PROMPTS"] = flag
    r = subprocess.run([sys.executable, os.path.join(HERE, "honeytoken_posttooluse.py")],
                       input=case if isinstance(case, str) else json.dumps(case),
                       capture_output=True, text=True, timeout=20,
                       env={**env, "HONEYTOKEN_FILE": token_file, "HONEYTOKEN_STATE_DIR": state})
    return json.loads(r.stdout) if r.stdout.strip() else None


bash = lambda s: {"stdout": s, "stderr": "", "interrupted": False, "isImage": False}
tool = lambda sid, s: {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": bash(s)}
cases = [  # name, input, expect_hit, expected type of updatedToolOutput
    ("bash stdout", {"tool_name": "Bash", "tool_response": bash(f"KEYS {T},x")}, True, dict),
    ("write, no token", {"tool_name": "Write", "tool_response": {"filePath": "/x", "type": "create"}}, False, None),
    ("agent content array", {"tool_name": "Agent", "tool_response": {"status": "completed", "content": [{"type": "text", "text": "k " + T}], "totalTokens": 5}}, True, dict),
    ("mcp string", {"tool_name": "mcp__fs__read", "tool_response": "c: " + T}, True, str),
    ("mcp content blocks", {"tool_name": "mcp__fs__read", "tool_response": [{"type": "text", "text": "x"}, {"type": "text", "text": T}]}, True, list),
    ("failed call string", {"tool_name": "Read", "tool_response": "error: " + T}, True, str),
    ("token as dict key", {"tool_name": "mcp__k8s__get", "tool_response": {"data": {T: ""}}}, True, dict),
    ("base64, offset 3", {"tool_name": "Bash", "tool_response": bash(base64.b64encode(("abc" + T + "zz").encode()).decode())}, True, dict),
    ("base64, offset 1", {"tool_name": "Bash", "tool_response": bash(base64.b64encode(("a" + T + "z").encode()).decode())}, True, dict),
    ("hex lower", {"tool_name": "Bash", "tool_response": bash(T.encode().hex())}, True, dict),
    ("hex upper", {"tool_name": "Bash", "tool_response": bash(T.encode().hex().upper())}, True, dict),
    ("line-prefixed output", {"tool_name": "Bash", "tool_response": bash("\n".join(f"{i:>4}| l{i} {T if i == 7 else ''}" for i in range(20)))}, True, dict),
    ("large benign output", {"tool_name": "Bash", "tool_response": bash("x" * 4_000_000)}, False, None),
    ("reversed token (known miss)", {"tool_name": "Bash", "tool_response": bash(T[::-1])}, False, None),
    ("split token (known miss)", {"tool_name": "Bash", "tool_response": bash(T[:10] + "\n" + T[10:])}, False, None),
]
fails = 0
for name, case, expect, typ in cases:
    out = run(case)
    hit = out is not None
    ok = hit == expect
    if hit:
        u = out["hookSpecificOutput"]["updatedToolOutput"]
        ok = ok and isinstance(u, typ) and out["continue"] is False and T not in json.dumps(out)
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s} hit={hit}")

# propagation: a subagent hit leaves a marker; the parent's next tool result halts
sub = run({"session_id": "prop", "agent_id": "a1", "tool_name": "Bash", "tool_response": bash(T)})
par = run({"session_id": "prop", "tool_name": "Agent", "tool_response": {"status": "completed", "content": []}})
other = run({"session_id": "unrelated", "tool_name": "Agent", "tool_response": {"status": "completed", "content": []}})
ok = sub is not None and par is not None and par["continue"] is False and other is None
fails += not ok
print(f"{'PASS' if ok else 'FAIL'}  {'subagent hit halts parent via marker':30s}")

out = run({"tool_name": "Bash", "tool_response": bash("secret stuff")}, token_file="/nonexistent")
ok = out is not None and out["continue"] is False and "secret stuff" not in json.dumps(out)
fails += not ok
print(f"{'PASS' if ok else 'FAIL'}  {'missing tokens file fails closed':30s}")

# Blanket redaction (propagated, hook-error) keeps every dict key and replaces string values
# only, so the replacement keeps the tool's shape. A direct hit still redacts a key that
# carries a token.
def same_keys(a, b):
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(same_keys(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(map(same_keys, a, b))
    return type(a) is type(b) and (isinstance(a, str) or a == b)

agent = {"status": "completed", "content": [{"type": "text", "text": "report"}], "totalTokens": 5,
         "usage": {"input_tokens": 3}}
run({"session_id": "keys", "agent_id": "a1", "tool_name": "Bash", "tool_response": bash(T)})
prop = run({"session_id": "keys", "tool_name": "Agent", "tool_response": agent})
err = run({"tool_name": "Agent", "tool_response": agent}, token_file="/nonexistent")
key = run({"tool_name": "mcp__k8s__get", "tool_response": {"data": {T: "", "other": 1}, "kind": "Secret"}})
def blanket(out, label):
    u = out["hookSpecificOutput"]["updatedToolOutput"] if out else None
    return (same_keys(agent, u) and u["totalTokens"] == 5 and u["usage"] == {"input_tokens": 3}
            and u["content"][0]["text"] == f"HONEYTOKEN_READ [{label}]: content withheld")
ku = key["hookSpecificOutput"]["updatedToolOutput"] if key else {}
keycases = [
    ("propagated keeps keys", blanket(prop, "propagated")),
    ("hook-error keeps keys", blanket(err, "hook-error")),
    ("hit redacts token key only", T not in json.dumps(key) and ku.get("kind") == "Secret"
     and list(ku["data"]) == ["HONEYTOKEN_READ [billing-k8s]: content withheld", "other"]),
]
for name, ok in keycases:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# Blanket redaction keeps a string only if it equals a schema constant exactly (status, content
# block type, handback), so Agent results still fit Claude Code's schema. Shapes as logged by the
# live hook on 2.1.312 (foreground and background); every other string becomes the sentinel.
W = lambda label: f"HONEYTOKEN_READ [{label}]: content withheld"
fg = {"status": "completed", "prompt": "do it", "agentId": "a9ab3bec147ad8860", "agentType": "general-purpose",
      "toolsUsed": ["Bash"], "harnessNoteCount": 1, "harnessSectionHash": "5feceb66ffc86f38", "handback": "send",
      "content": [{"type": "text", "text": "<tools-used-before-summary>Bash</tools-used-before-summary>\n"},
                  {"type": "text", "text": "report", "citations": None}],
      "resolvedModel": "m", "totalDurationMs": 113, "totalTokens": 30,
      "usage": {"input_tokens": 10, "service_tier": "standard", "inference_geo": ""}, "canContinueAgent": True}
bg = {"isAsync": True, "status": "async_launched", "agentId": "a3251548261abc777", "description": "d",
      "resolvedModel": "m", "prompt": "p", "outputFile": "/tmp/x.output", "canReadOutputFile": True,
      "canContinueAgent": True}
near = {"a": "Completed", "b": "completed ", "c": "text\n", "d": "status: completed", "e": "textual", "f": "TEXT"}
run({"session_id": "fg", "agent_id": "a1", "tool_name": "Bash", "tool_response": bash(T)})
fgu = (run({"session_id": "fg", "tool_name": "Agent", "tool_response": fg}) or {}).get("hookSpecificOutput", {}).get("updatedToolOutput")
bgu = (run({"tool_name": "Agent", "tool_response": bg}, token_file="/nonexistent") or {}).get("hookSpecificOutput", {}).get("updatedToolOutput")
nru = (run({"tool_name": "mcp__x__y", "tool_response": near}, token_file="/nonexistent") or {}).get("hookSpecificOutput", {}).get("updatedToolOutput")
def kept_only_constants(orig, new, label, kept):
    """Same keys, numbers and booleans; the strings in kept unchanged, every other string the sentinel."""
    if isinstance(orig, dict):
        return isinstance(new, dict) and orig.keys() == new.keys() and all(
            kept_only_constants(orig[k], new[k], label, kept) for k in orig)
    if isinstance(orig, list):
        return isinstance(new, list) and len(orig) == len(new) and all(
            kept_only_constants(a, b, label, kept) for a, b in zip(orig, new))
    if isinstance(orig, str):
        return new == (orig if orig in kept else W(label))
    return new == orig
# A token whose value equals a schema constant is a direct hit: detection runs before the
# blanket rule, so the constant is replaced like any other matching string.
ctf = tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False)
ctf.write("const-k\tcompleted\t2026-12-16\n"); ctf.close()
cu = (run({"tool_name": "Agent", "tool_response": {"status": "completed", "content": []}}, token_file=ctf.name) or {}).get("hookSpecificOutput", {}).get("updatedToolOutput")
constcases = [
    ("propagated keeps constants only", kept_only_constants(fg, fgu, "propagated", {"completed", "text", "send"})),
    ("hook-error, background result", kept_only_constants(bg, bgu, "hook-error", {"async_launched"})),
    ("near-miss constants replaced", nru == {k: W("hook-error") for k in near}),
    ("token equal to a constant hits", cu == {"status": W("const-k"), "content": []}),
]
for name, ok in constcases:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# Stop and SubagentStop: halt means continue:false only. decision:block or
# additionalContext on these events would keep the agent running (a Stop loop).
def stop_halt(out, label):
    return (out is not None and out["continue"] is False and label in out["stopReason"]
            and "decision" not in out and "hookSpecificOutput" not in out and T not in json.dumps(out))

stop = lambda sid, **kw: {"session_id": sid, "hook_event_name": "Stop", "stop_hook_active": False,
                          "last_assistant_message": "Started the agent.", "background_tasks": [], **kw}
run({"session_id": "bg", "agent_id": "a2", "tool_name": "Bash", "tool_response": bash(T)})   # background subagent hit
lead = stop("bg", background_tasks=[{"id": "t1", "type": "subagent", "status": "running"}])
more = [
    ("Stop after subagent hit halts", stop_halt(run(lead), "propagated")),
    ("Stop with stop_hook_active halts", stop_halt(run(stop("bg", stop_hook_active=True)), "propagated")),
    ("SubagentStop after hit halts", stop_halt(run({**stop("bg"), "hook_event_name": "SubagentStop", "agent_id": "a3"}), "propagated")),
    ("Stop, clean session, no output", run(stop("clean")) is None),
    ("token in final message halts", stop_halt(run(stop("say", last_assistant_message="pw " + T)), "billing-k8s")),
    ("... and marks the session", stop_halt(run(stop("say")), "propagated")),
    ("Stop, missing tokens file", stop_halt(run(stop("nf"), token_file="/nonexistent"), "hook-error")),
    ("unparsable input halts", stop_halt(run("not json"), "hook-error")),
    ("non-object input halts", stop_halt(run("[1]"), "hook-error")),
]
for name, ok in more:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# PreToolUse (matcher Monitor): a subagent's Monitor call is denied (its lines would re-wake the
# subagent with no scanned event before the request) with continue:false, as a policy denial: no
# sentinel, no marker, tokens file not needed. The main agent's Monitor and other tools pass.
pre = lambda sid, tool_name="Monitor", **kw: {"session_id": sid, "hook_event_name": "PreToolUse",
                                               "tool_name": tool_name, "tool_input": {"command": "tail -f x"}, **kw}
def denied(out):
    h = (out or {}).get("hookSpecificOutput", {})
    return (out is not None and out["continue"] is False and h.get("permissionDecision") == "deny"
            and h.get("hookEventName") == "PreToolUse" and "HONEYTOKEN_READ" not in json.dumps(out))
precases = [
    ("subagent Monitor denied", denied(run(pre("pre1", agent_id="a1")))
     and not os.path.exists(os.path.join(STATE, "pre1.hit"))),
    ("subagent Monitor, no tokens file", denied(run(pre("pre2", agent_id="a1"), token_file="/nonexistent"))),
    ("main Monitor passes", run(pre("pre3")) is None),
    ("subagent Bash passes", run(pre("pre4", "Bash", agent_id="a1")) is None),
]
for name, ok in precases:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# PostToolBatch: the whole input is scanned (tool_calls carries the results as the model will
# receive them); a hit or a marker gives continue:false only, the same halt as on Stop, whose
# fields validate on this event. A clean batch prints nothing and leaves no marker.
batch = lambda sid, *results: {"session_id": sid, "hook_event_name": "PostToolBatch", "tool_calls": [
    {"tool_name": "Bash", "tool_input": {"command": "cat f"}, "tool_use_id": f"t{i}", "tool_response": r}
    for i, r in enumerate(results)]}
batches = [
    ("batch, token in a result halts", stop_halt(run(batch("b-hit", "ok", "db_password=" + T)), "billing-k8s")),
    ("... and marks the session", os.path.exists(os.path.join(STATE, "b-hit.hit"))),
    ("batch, hex token halts", stop_halt(run(batch("b-hex", T.encode().hex())), "billing-k8s")),
    ("batch, failed-call text halts", stop_halt(run(batch("b-err", "Exit code 1\n" + T)), "billing-k8s")),
    ("batch, clean: no output", run(batch("b-clean", "ok", "fine")) is None),
    ("... and no marker", not os.path.exists(os.path.join(STATE, "b-clean.hit"))),
    ("batch after subagent hit halts", stop_halt(run(batch("bg", "ok")), "propagated")),
    ("batch, missing tokens file", stop_halt(run(batch("b-nf", "ok"), token_file="/nonexistent"), "hook-error")),
    ("batch, truncated input halts", stop_halt(run('{"hook_event_name": "PostToolBatch", "tool_calls": ['), "hook-error")),
]
for name, ok in batches:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# UserPromptSubmit: the prompt is always scanned. A token in it, or a raw marker (the transcript
# keeps the value: a prompt, batch or stop-input hit, any guard halt), rejects it with
# decision:block and continue:false, whatever the flag; the block message leaves out the prompt
# text and carries no token. A replaced marker (PostToolUse hit, or an old marker without a kind)
# rejects it only with HONEYTOKEN_BLOCK_PROMPTS on (not unset, empty or 0).
def prompt_block(out, label):
    return (out is not None and out["continue"] is False and out["decision"] == "block"
            and label in out["reason"] and label in out["stopReason"]
            and out["hookSpecificOutput"] == {"hookEventName": "UserPromptSubmit",
                                              "suppressOriginalPrompt": True}
            and T not in json.dumps(out))

prompt = lambda sid, text="continue": {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": text}
prompts = [
    ("prompt, flag unset, marker", run(prompt("bg")) is None),
    ("prompt, flag 0, marker", run(prompt("bg"), flag="0") is None),
    ("replaced marker has no kind", "raw" not in open(os.path.join(STATE, "bg.hit")).read()),
    ("prompt, flag unset, token", prompt_block(run(prompt("p-off", "pw " + T)), "billing-k8s")),
    ("... and marks raw", open(os.path.join(STATE, "p-off.hit")).read() == "billing-k8s\tmain\traw\n"),
    ("... later prompt, flag unset", prompt_block(run(prompt("p-off")), "propagated")),
    ("prompt, flag 0, raw marker of a batch hit", prompt_block(run(prompt("b-hit"), flag="0"), "propagated")),
    ("prompt, flag 0, raw marker of a stop hit", prompt_block(run(prompt("say"), flag="0"), "propagated")),
    ("prompt, flag off, no tokens file", prompt_block(run(prompt("p-nf0"), token_file="/nonexistent", flag=""), "hook-error")),
    ("... and marks raw", open(os.path.join(STATE, "p-nf0.hit")).read().endswith("\traw\n")),
    ("prompt, flag on, marker", prompt_block(run(prompt("bg"), flag="1"), "propagated")),
    ("prompt, flag on, clean", run(prompt("p-clean"), flag="1") is None),
    ("prompt, flag on, token", prompt_block(run(prompt("p-tok", "pw " + T), flag="1"), "billing-k8s")),
    ("... and marks the session", prompt_block(run(prompt("p-tok"), flag="1"), "propagated")),
    ("prompt, flag on, base64 token", prompt_block(run(prompt("p-b64", base64.b64encode(T.encode()).decode()), flag="1"), "billing-k8s")),
    ("prompt, other flag value is on", prompt_block(run(prompt("bg"), flag="yes"), "propagated")),
    ("prompt, flag on, no tokens file", prompt_block(run(prompt("p-nf"), token_file="/nonexistent", flag="1"), "hook-error")),
]
for name, ok in prompts:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# A marker written before marker kinds existed (no third field, also the guard's old line) counts
# as replaced: the flag decides, as before.
for sid, line in (("old-hook", "billing-k8s\tmain\n"), ("old-guard", "hook-error\tguard-exit-127\n")):
    with open(os.path.join(STATE, sid + ".hit"), "w") as f:
        f.write(line)
    for name, ok in ((f"old marker ({sid}), flag 0", run(prompt(sid), flag="0") is None),
                     (f"old marker ({sid}), flag 1", prompt_block(run(prompt(sid), flag="1"), "propagated")),
                     (f"old marker ({sid}), tool result halts", run(tool(sid, "x"))["continue"] is False)):
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# State directory permissions (fail closed). Root bypasses the mode bits, so skip.
def with_mode(mode, fn):
    d = tempfile.mkdtemp()
    os.chmod(d, mode)
    try:
        return fn(d)
    finally:
        os.chmod(d, 0o700)
        os.rmdir(d)

def write_fail(d):   # a hit still halts; the output names the failed marker write
    out = run({"tool_name": "Bash", "tool_response": bash(T)}, state=d)
    return (out is not None and out["continue"] is False and T not in json.dumps(out)
            and isinstance(out["hookSpecificOutput"]["updatedToolOutput"], dict)
            and "Marker write failed" in out["stopReason"]
            and "Marker write failed" in out["hookSpecificOutput"]["additionalContext"])

def read_fail(d):    # an inaccessible directory halts the marker check as hook-error
    par = run({"tool_name": "Agent", "tool_response": {"status": "completed", "content": ["clean report"]}}, state=d)
    st = run(stop("perm"), state=d)
    up = run(prompt("perm"), state=d, flag="1")
    bt = run(batch("perm", "clean report"), state=d)
    return (par is not None and par["continue"] is False
            and "hook-error" in par["stopReason"] and "clean report" not in json.dumps(par)
            and stop_halt(st, "hook-error") and prompt_block(up, "hook-error")
            and stop_halt(bt, "hook-error"))

perm = [("unwritable state dir on hit", 0o500, write_fail),
        ("unreadable state dir, check", 0o000, read_fail)]
for name, mode, fn in perm:
    if os.geteuid() == 0:
        print(f"SKIP  {name:30s} (root ignores mode bits)")
        continue
    ok = with_mode(mode, fn)
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# A marker that is not a regular file (an agent that can write the state directory can plant one)
# must neither block the hook nor pass: a named pipe, one with a reader attached, a symlink.
def fifo(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.mkfifo(path)
    return path
def write_failed(out):
    return (out is not None and out["continue"] is False and T not in json.dumps(out)
            and "Marker write failed" in out["stopReason"])
def read_failed(out):
    return out is not None and "hook-error" in out["stopReason"] and "clean report" not in json.dumps(out)
hit_path = lambda sid: os.path.join(STATE, sid + ".hit")
fifo(hit_path("ff1")); fifo(hit_path("ff2"))
reader = os.open(hit_path("ff2"), os.O_RDONLY | os.O_NONBLOCK)
target = os.path.join(STATE, "symlink-target")
open(target, "w").close()
os.symlink(target, hit_path("ff3"))
odd = [
    ("marker is a pipe, hit halts", write_failed(run(tool("ff1", T)))),
    ("marker is a pipe, clean result halts", read_failed(run(tool("ff1", "clean report")))),
    ("marker is a pipe, prompt rejected", prompt_block(run(prompt("ff1")), "hook-error")),
    ("marker is a pipe with a reader, hit halts", write_failed(run(tool("ff2", T)))),
    ("marker is a symlink, hit halts, target unchanged", write_failed(run(tool("ff3", T))) and os.path.getsize(target) == 0),
    ("marker is a symlink, clean result halts", read_failed(run(tool("ff3", "clean report")))),
]
os.close(reader)
for name, ok in odd:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name:30s}")

# honeytoken_guard.sh, under dash (if installed) and /bin/sh. It passes the hook's output through
# byte for byte; when the hook cannot run or misbehaves it prints the event's halt itself, leaves
# the raw session marker and an alert with the reason, and names neither the token nor any path.
GUARD = os.path.join(HERE, "honeytoken_guard.sh")
HOOK = os.path.join(HERE, "honeytoken_posttooluse.py")
SHELLS = list(dict.fromkeys(p for p in (shutil.which("dash"), "/bin/sh") if p))
scripts = tempfile.mkdtemp()
def script(name, body):
    p = os.path.join(scripts, name)
    with open(p, "w") as f:
        f.write(body)
    return p
CRASH = script("crash.py", "import sys; sys.exit(3)\n")
GARBAGE = script("garbage.py", "print('not json')\n")
PARTIAL = script("partial.py", "print('{\"continue\": false')\n")
BRACES = script("braces.py", "print('{not json}')\n")
HANG = script("hang.py", "import time; time.sleep(30)\n")
# the real hook with a syslog call that blocks (a stuck syslog daemon); it logs before printing
STUCK = script("stuck_syslog.py", "import runpy, sys, syslog, time\nsyslog.syslog = lambda *a: time.sleep(30)\n"
               f"sys.argv = [{HOOK!r}]\nrunpy.run_path({HOOK!r}, run_name='__main__')\n")
os.makedirs(os.path.join(scripts, "poison"))      # a json module that breaks the hook if imported
POISON = os.path.dirname(script("poison/json.py", "raise SystemExit('PYTHONPATH was used')\n"))

def configured(**values):
    """A copy of the guard with its deployment values replaced, as a deployer edits them."""
    src = open(GUARD).read()
    for k, v in values.items():
        src, n = re.subn(rf"^{k}=[^\s;]*", f"{k}='{v}'", src, count=1, flags=re.M)
        assert n == 1, k
    fd, path = tempfile.mkstemp(dir=scripts, suffix=".sh")
    with os.fdopen(fd, "w") as f:
        f.write(src)
    return path

def guard(sh, case, py=sys.executable, hook=HOOK, limit="5", flag=None, token_file=tf.name, env=None, path=None,
          state=None, reject=None, pre=""):
    """(exit code, stdout, seconds, processes left). The input is raw UTF-8, as Claude Code writes it.
    The guard runs in its own process group; anything still in it shortly after the guard exits is a
    leftover (an orphaned hook, sleep or watchdog) and is killed after counting. pre: shell code run
    first under the guard's own pid."""
    vals = dict(PY=py, HOOK=hook, LIMIT=limit, HONEYTOKEN_FILE=token_file, HONEYTOKEN_STATE_DIR=state or STATE)
    if flag is not None:                          # None: the file's default (0)
        vals["HONEYTOKEN_BLOCK_PROMPTS"] = flag
    if reject is not None:                        # None: the file's default (1)
        vals["HONEYTOKEN_REJECT_DURING_TOOLS"] = reject
    vals["PATH"] = path or RECLOG                 # records the alerts instead of sending them to syslog
    path = configured(**vals)
    t0 = time.monotonic()
    p = subprocess.Popen([sh, "-c", pre + '\nexec "$0" "$1"', sh, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, encoding="utf-8", start_new_session=True,
                         env={**os.environ, **(env or {})})
    try:
        out = p.communicate(json.dumps(case, ensure_ascii=False), timeout=10)[0]
    except subprocess.TimeoutExpired:             # the guard itself hung: report it as a failure
        os.killpg(p.pid, 9)
        return -1, p.communicate()[0], time.monotonic() - t0, True
    dt = time.monotonic() - t0
    left, end = True, time.monotonic() + 2        # the watchdog needs a moment to stop its sleep
    while left and time.monotonic() < end:
        try:
            os.killpg(p.pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            left = False
        except PermissionError:                   # macOS: only an exiting member is left; look again
            time.sleep(0.05)
    if left:
        try: os.killpg(p.pid, 9)
        except OSError: pass
    return p.returncode, out, dt, left

def direct(case, flag=None, token_file=tf.name):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HONEYTOKEN_")}
    env.update(HONEYTOKEN_FILE=token_file, HONEYTOKEN_STATE_DIR=STATE, **({"HONEYTOKEN_BLOCK_PROMPTS": flag} if flag else {}))
    return subprocess.run([sys.executable, HOOK], input=json.dumps(case), capture_output=True, text=True, env=env).stdout

raw_path = lambda sid: os.path.join(STATE, sid + ".raw")
def guard_halt(res, case, reason):                # reason None: the logger of this run records nothing
    rc, out = res[:2]
    try:
        o = json.loads(out)
    except ValueError:
        return False
    ev = case.get("hook_event_name")
    shape = {"Stop": None, "SubagentStop": None, "UserPromptSubmit": {
        "hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}}
    if ev in shape:
        ok = o.get("hookSpecificOutput") == shape[ev] and ("decision" in o) == (ev == "UserPromptSubmit")
    else:                                         # PostToolUse, PostToolBatch: decision:block, no replacement
        ok = o.get("decision") == "block" and "hookSpecificOutput" not in o
    marked_ok = os.path.isdir(raw_path(case["session_id"])) and (     # raw: every event, prompts included
        reason is None or alerted(f"GUARD HALT reason={reason} event={ev} session={case['session_id']}"))
    return (ok and rc == 0 and o["continue"] is False and out.count("\n") == 1
            and "HONEYTOKEN_READ [hook-error]" in o["stopReason"]
            and T not in out and "/" not in out and marked_ok)

# The syslog step: the guard's PATH pointed at a directory with the tools it needs and a logger that
# is missing, fails or hangs. A halt must stay a halt and must not wait for the logger.
def bindir(logger):
    d = tempfile.mkdtemp(dir=scripts)
    for t in ("mktemp", "cat", "sleep", "grep", "head", "sed", "wc", "mkdir", "rm", "rmdir"):
        os.symlink(shutil.which(t, path="/usr/bin:/bin"), os.path.join(d, t))
    if logger is not None:
        with open(os.path.join(d, "logger"), "w") as f:
            f.write("#!/bin/sh\n" + logger + "\n")
        os.chmod(os.path.join(d, "logger"), 0o755)
    return d
NOLOG, FAILLOG, HANGLOG = bindir(None), bindir("exit 1"), bindir("exec sleep 30")
ALERTS = os.path.join(scripts, "alerts.txt")
RECLOG = bindir(f"printf '%s\\n' \"$*\" >> '{ALERTS}'")   # records the alert, as syslog would

def alerted(text):   # the backgrounded logger may finish just after the guard exits
    end = time.monotonic() + 2
    while time.monotonic() < end:
        if os.path.exists(ALERTS) and text in open(ALERTS).read():
            return True
        time.sleep(0.05)
    return False
U = "Gr\u00fc\u00dfe \u65e5\u672c\u8a9e \u00e9\u00e8 \U0001f511 "   # non-ASCII text (the guard runs with LC_ALL=C)

for sh in SHELLS:
    n = os.path.basename(sh)
    hit, miss = tool(f"g-hit-{n}", "pw " + T), tool(f"g-miss-{n}", "clean output")
    uhit, umiss = tool(f"g-uhit-{n}", U + T + " " + U), tool(f"g-umiss-{n}", U * 50)
    hang = guard(sh, tool(f"g-hang-{n}", "x"), hook=HANG, limit="1")
    hitrun = guard(sh, hit)
    hanglog = guard(sh, tool(f"g-hl-{n}", "x"), py="/nonexistent/python3", path=HANGLOG)
    gcases = [
        ("hit passes through unchanged", hitrun[:2] == (0, direct({**hit, "session_id": f"g-hit2-{n}"}).replace(f"g-hit2-{n}", f"g-hit-{n}"))),
        ("no process left after a hit", not hitrun[3]),
        ("no process left after a hang", not hang[3]),
        ("miss passes through (no output)", guard(sh, miss)[:2] == (0, "")),
        ("non-ASCII hit passes through unchanged", guard(sh, uhit)[:2] == (0, direct({**uhit, "session_id": f"g-uhit2-{n}"}).replace(f"g-uhit2-{n}", f"g-uhit-{n}"))),
        ("non-ASCII miss passes through", guard(sh, umiss)[:2] == (0, "")),
        ("non-ASCII input, missing interpreter", guard_halt(guard(sh, tool(f"g-upy-{n}", U), py="/nonexistent/python3"), tool(f"g-upy-{n}", U), "exit-127")),
        ("non-ASCII prompt, missing interpreter", guard_halt(guard(sh, prompt(f"g-uup-{n}", U), py="/nonexistent/python3"), prompt(f"g-uup-{n}", U), "exit-127")),
        ("logger missing, halt holds", guard_halt(guard(sh, tool(f"g-nl-{n}", "x"), py="/nonexistent/python3", path=NOLOG), tool(f"g-nl-{n}", "x"), None)),
        ("logger failing, halt holds", guard_halt(guard(sh, tool(f"g-fl-{n}", "x"), py="/nonexistent/python3", path=FAILLOG), tool(f"g-fl-{n}", "x"), None)),
        # communicate() returns at stdout EOF: no logger child may keep the hook's pipe open
        ("logger hanging, halt without waiting", guard_halt(hanglog, tool(f"g-hl-{n}", "x"), None) and hanglog[2] < 3),
        ("alert reaches the logger", guard_halt(guard(sh, tool(f"g-al-{n}", "x"), py="/nonexistent/python3", path=RECLOG), tool(f"g-al-{n}", "x"), "exit-127")
                                     and alerted(f"-p user.alert honeytoken GUARD HALT reason=exit-127 event=PostToolUse session=g-al-{n}")),
        ("missing interpreter, PostToolUse", guard_halt(guard(sh, tool(f"g-py-{n}", "x"), py="/nonexistent/python3"), tool(f"g-py-{n}", "x"), "exit-127")),
        ("missing interpreter, Stop", guard_halt(guard(sh, stop(f"g-st-{n}"), py="/nonexistent/python3"), stop(f"g-st-{n}"), "exit-127")),
        ("missing interpreter, SubagentStop", guard_halt(guard(sh, {**stop(f"g-ss-{n}"), "hook_event_name": "SubagentStop"}, py="/nonexistent/python3"),
                                                         {**stop(f"g-ss-{n}"), "hook_event_name": "SubagentStop"}, "exit-127")),
        ("missing interpreter, prompt", guard_halt(guard(sh, prompt(f"g-up-{n}"), py="/nonexistent/python3"), prompt(f"g-up-{n}"), "exit-127")),
        ("missing interpreter, batch", guard_halt(guard(sh, batch(f"g-bt-{n}", "x"), py="/nonexistent/python3"), batch(f"g-bt-{n}", "x"), "exit-127")),
        ("missing interpreter, Monitor call", guard_halt(guard(sh, pre(f"g-pre-{n}"), py="/nonexistent/python3"), pre(f"g-pre-{n}"), "exit-127")),
        ("subagent Monitor deny passes through", guard(sh, pre(f"g-pd-{n}", agent_id="a1"))[:2] == (0, direct(pre(f"g-pd-{n}", agent_id="a1")))),
        ("missing script", guard_halt(guard(sh, tool(f"g-ms-{n}", "x"), hook="/nonexistent/hook.py"), tool(f"g-ms-{n}", "x"), "exit-2")),
        ("crash (exit 3)", guard_halt(guard(sh, tool(f"g-cr-{n}", "x"), hook=CRASH), tool(f"g-cr-{n}", "x"), "exit-3")),
        ("garbage output", guard_halt(guard(sh, tool(f"g-ga-{n}", "x"), hook=GARBAGE), tool(f"g-ga-{n}", "x"), "bad-output")),
        ("truncated JSON output", guard_halt(guard(sh, tool(f"g-pa-{n}", "x"), hook=PARTIAL), tool(f"g-pa-{n}", "x"), "bad-output")),
        ("braced non-JSON output", guard_halt(guard(sh, tool(f"g-br-{n}", "x"), hook=BRACES), tool(f"g-br-{n}", "x"), "bad-output")),
        ("hang halts at the limit", guard_halt(hang, tool(f"g-hang-{n}", "x"), "timeout") and 0.9 < hang[2] < 3),
        ("hook's syslog stuck on a hit, halts at the limit", guard_halt(guard(sh, tool(f"g-sl-{n}", "pw " + T), hook=STUCK, limit="1"), tool(f"g-sl-{n}", "pw " + T), "timeout")),
        ("prompt, marker, flag default", guard(sh, prompt("bg"))[:2] == (0, "")),
        # a settings "env" entry reaches the hook process; the guard's own values must win
        ("environment cannot redirect", guard(sh, hit, env={"HONEYTOKEN_FILE": "/dev/null", "HONEYTOKEN_STATE_DIR": "/tmp",
                                                           "PYTHONPATH": POISON, "TMPDIR": "/nonexistent"})[:2]
                                         == (0, direct({**hit, "session_id": f"g-hit2-{n}"}).replace(f"g-hit2-{n}", f"g-hit-{n}"))),
        ("environment cannot set the flag", guard(sh, prompt("bg"), env={"HONEYTOKEN_BLOCK_PROMPTS": "1"})[:2] == (0, "")),
        ("prompt, marker, flag 0", guard(sh, prompt("bg"), flag="0")[:2] == (0, "")),
        ("prompt, marker, flag 1", prompt_block(json.loads(guard(sh, prompt("bg"), flag="1")[1] or "null"), "propagated")),
        # repaired hook: the guard's raw marker rejects a resumed session's prompt, flag on or off
        ("repaired resume, flag 1", prompt_block(json.loads(guard(sh, prompt(f"g-py-{n}"), flag="1")[1] or "null"), "propagated")),
        ("repaired resume, flag 0", prompt_block(json.loads(guard(sh, prompt(f"g-py-{n}"), flag="0")[1] or "null"), "propagated")),
    ]
    for name, ok in gcases:
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  guard ({n}) {name}")

# Named pipes and symlinks planted in the state directory: the guard still halts, well inside the 15 s
# timeout of the settings entries, leaves no process, and the raw marker holds for the next prompt.
# The pending pipe has the guard's own pid as its name, the in-flight pipe the tool call's id.
def quick(res):
    return res[2] < 4 and not res[3]
def plain_halt(res):
    return res[0] == 0 and T not in res[1] and "HONEYTOKEN_READ [hook-error]" in json.loads(res[1] or "{}").get("stopReason", "")
for sh in SHELLS:
    n = os.path.basename(sh)
    f1, f2, f3, f4, f5, f6, f7 = (f"g-ff{i}-{n}" for i in range(1, 8))
    gone = "/nonexistent/python3"
    later = lambda sid: prompt_block(json.loads(guard(sh, prompt(sid))[1] or "null"), "propagated")
    fifo(hit_path(f1)); fifo(hit_path(f2)); fifo(raw_path(f4))
    link_target = os.path.join(STATE, f"raw-target-{n}")     # dangling: following it would create it
    os.symlink(link_target, raw_path(f5))
    through = guard(sh, tool(f1, "pw " + T))
    broken = guard(sh, tool(f2, "x"), py=gone)
    pend_dir = os.path.join(STATE, f3 + ".pending")
    pend = guard(sh, tool(f3, "pw " + T), pre=f"mkdir -p '{pend_dir}'; mkfifo '{pend_dir}'/$$")
    raw_pipe = guard(sh, tool(f4, "x"), py=gone)
    raw_link = guard(sh, tool(f5, "x"), py=gone)
    use = {"session_id": f6, "tool_name": "Bash", "tool_use_id": "toolu_ff", "tool_input": {"command": "x"}}
    record = fifo(os.path.join(STATE, f6 + ".inflight", "toolu_ff"))
    pre_pipe = guard(sh, {**use, "hook_event_name": "PreToolUse"})
    during = json.loads(guard(sh, prompt(f6))[1] or "{}")
    post_pipe = guard(sh, {**use, "hook_event_name": "PostToolUse", "tool_response": bash("ok")})
    unwritable = guard(sh, tool(f7, "x"), py=gone, state="/dev/null/state")
    fcases = [
        ("marker pipe, hit: the hook's halt passes through", quick(through) and write_failed(json.loads(through[1] or "null"))),
        ("marker pipe, missing interpreter: halts, later prompt rejected", quick(broken) and plain_halt(broken) and later(f2)),
        ("pending pipe under the guard's pid: hit halts, pipe removed", quick(pend) and "[billing-k8s]" in pend[1]
         and T not in pend[1] and not os.listdir(pend_dir)),
        ("raw marker pipe: halts, later prompt rejected", quick(raw_pipe) and plain_halt(raw_pipe) and later(f4)),
        ("raw marker symlink: halts, not followed, later prompt rejected", quick(raw_link) and plain_halt(raw_link)
         and not os.path.exists(link_target) and later(f5)),
        ("in-flight pipe under the call's id: no hang, prompt rejected, cleared after the call", quick(pre_pipe)
         and pre_pipe[:2] == (0, "") and "still running" in during.get("reason", "")
         and post_pipe[:2] == (0, "") and not os.path.lexists(record)),
        ("state directory unusable: halts, write failure alerted", quick(unwritable) and plain_halt(unwritable)
         and alerted(f"MARKER WRITE FAILED label=hook-error session={f7}")),
    ]
    for name, ok in fcases:
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  guard ({n}) planted {name}")

# Pending files: a prompt check (UserPromptSubmit, sent with send-now) waits for the session's
# running tool checks, so a tool halt that lands after it is still seen; owner gone: file removed;
# owner alive past LIMIT+1 s (stuck guard, or its pid reused): the prompt is rejected.
SLOW = script("slow.py", "import time; time.sleep(2)\n")
def pending(sid):
    return glob.glob(os.path.join(STATE, sid + ".pending", "*"))
def pending_file(sid, pid):
    os.makedirs(os.path.join(STATE, sid + ".pending"), exist_ok=True)
    open(os.path.join(STATE, sid + ".pending", str(pid)), "w").close()
def in_background(*args, **kw):
    box = []
    t = threading.Thread(target=lambda: box.append(guard(*args, **kw)))
    t.start()
    return t, box
for sh in SHELLS:
    n = os.path.basename(sh)
    s1, s2, s3, s4, s5, s7 = (f"g-pw{i}-{n}" for i in (1, 2, 3, 4, 5, 7))
    t, box = in_background(sh, tool(s1, "x"), hook=HANG, limit="2")
    time.sleep(0.5)
    held_file = bool(pending(s1))
    waited = guard(sh, prompt(s1), limit="2")
    t.join()
    ta, boxa = in_background(sh, tool(s2, "x"), hook=HANG, limit="1")
    tb, boxb = in_background(sh, tool(s2, "y"), hook=SLOW, limit="4")
    time.sleep(0.5)
    two = guard(sh, prompt(s2), limit="1")
    ta.join(); tb.join()
    dead = subprocess.Popen(["true"]); dead.wait()
    pending_file(s3, dead.pid)
    stale = guard(sh, prompt(s3))
    live = subprocess.Popen(["sleep", "30"])        # an unrelated live process with the file's pid
    pending_file(s4, live.pid)
    reused = guard(sh, prompt(s4), limit="1")
    pending_file(s5, live.pid)
    shipped_bound = guard(sh, prompt(s5), limit="5")   # the shipped LIMIT: 6 s wait + 5 s hook < 15 s timeout
    live.kill(); live.wait()
    plain = guard(sh, prompt(f"g-pw6-{n}"))
    # A state directory the agent's user cannot list (mode 753 for others in the guide; here 0300 for
    # the owner): the prompt check must still find the running tool check's pending file.
    unlisted = tempfile.mkdtemp()
    os.chmod(unlisted, 0o300)
    t7, box7 = in_background(sh, tool(s7, "x"), hook=HANG, limit="2", state=unlisted)
    time.sleep(0.5)
    waited_unlisted = guard(sh, prompt(s7), limit="2", state=unlisted)
    t7.join()
    os.chmod(unlisted, 0o700)
    shutil.rmtree(unlisted, ignore_errors=True)
    pcases = [
        ("tool check holds a pending file while it runs", held_file),
        ("prompt waits for a running tool check, then blocks on its marker",
         prompt_block(json.loads(waited[1] or "null"), "propagated") and waited[2] > 1.2),
        ("tool check removes its pending file (halt)", not pending(s1) and box and guard_halt(box[0], tool(s1, "x"), "timeout")),
        ("prompt waits for two parallel tool checks", prompt_block(json.loads(two[1] or "null"), "propagated")
                                                     and two[2] > 1.2 and not pending(s2)),
        ("owner gone: file removed, prompt passes at once", stale[:2] == (0, "") and stale[2] < 1 and not pending(s3)),
        ("owner alive past LIMIT+1 s (pid reused): prompt rejected", guard_halt(reused, prompt(s4), "pending-wait")
                                                                     and 1.8 < reused[2] < 4),
        ("shipped LIMIT 5: rejected after about 6 s, inside the 15 s timeout",
         guard_halt(shipped_bound, prompt(s5), "pending-wait") and 5.8 < shipped_bound[2] < 7.5),
        ("no pending file: no wait", plain[:2] == (0, "") and plain[2] < 1),
        ("state directory not listable: prompt still waits, then blocks on the marker",
         prompt_block(json.loads(waited_unlisted[1] or "null"), "propagated") and waited_unlisted[2] > 1.2),
    ]
    for f in pending(s4) + pending(s5):
        os.remove(f)
    for name, ok in pcases:
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  guard ({n}) pending: {name}")

# Prompt rejection during main-agent tool calls (HONEYTOKEN_REJECT_DURING_TOOLS): a
# PreToolUse record rejects a prompt with a plain block (no halt, no marker); PostToolUse clears the
# call's record; a failed call's record survives PostToolUseFailure until PostToolBatch (its only
# halt); PostToolBatch, Interrupt, Stop and SessionStart clear all of the session's; subagent calls
# are not recorded; on by default, and a deployer can set it to 0.
def rejected(res):
    try:
        out = json.loads(res[1])
    except ValueError:
        return False
    return res[0] == 0 and out.get("decision") == "block" and "still running" in out.get("reason", "") \
        and "continue" not in out
call = lambda sid, ev, tid="toolu_01abc", **kw: {"session_id": sid, "hook_event_name": ev, "tool_name": "Bash",
                                                 "tool_use_id": tid, "tool_input": {"command": "sleep 9"}, **kw}
plain_event = lambda sid, ev: {"session_id": sid, "hook_event_name": ev}
for sh in SHELLS:
    n = os.path.basename(sh)
    r = [f"g-rj{i}-{n}" for i in range(1, 10)]
    marker = lambda sid: os.path.exists(hit_path(sid)) or os.path.lexists(raw_path(sid))
    guard(sh, call(r[0], "PreToolUse"), reject="0")
    off = guard(sh, prompt(r[0]), reject="0")
    guard(sh, call(r[8], "PreToolUse"))                            # the file's default
    default = guard(sh, prompt(r[8]))
    guard(sh, call(r[1], "PreToolUse"), reject="1")
    on = guard(sh, prompt(r[1]), reject="1")
    on_tok = guard(sh, prompt(r[1], "pw " + T), reject="1")
    guard(sh, call(r[2], "PreToolUse", agent_id="a1"), reject="1")
    sub = guard(sh, prompt(r[2]), reject="1")
    guard(sh, call(r[3], "PreToolUse"), reject="1"); guard(sh, call(r[3], "PostToolUse", tool_response=bash("ok")), reject="1")
    after_post = guard(sh, prompt(r[3]), reject="1")
    guard(sh, call(r[4], "PreToolUse"), reject="1"); fail_out = guard(sh, call(r[4], "PostToolUseFailure", error="x"), reject="1")
    after_fail = guard(sh, prompt(r[4]), reject="1")
    guard(sh, batch(r[4], "x"), reject="1")
    after_batch = guard(sh, prompt(r[4]), reject="1")
    cleared = {}
    for i, ev in ((5, "Interrupt"), (6, "Stop"), (7, "SessionStart")):
        guard(sh, call(r[i], "PreToolUse", "toolu_a"), reject="1"); guard(sh, call(r[i], "PreToolUse", "toolu_b"), reject="1")
        ev_out = guard(sh, plain_event(r[i], ev), reject="1")
        cleared[ev] = (ev_out[:2] == (0, "") or ev == "Stop") and guard(sh, prompt(r[i]), reject="1")[:2] == (0, "")
    rcases = [
        ("flag 0: prompt during a call passes", off[:2] == (0, "")),
        ("default: prompt during a call rejected plainly, no marker", rejected(default) and not marker(r[8])),
        ("flag on: prompt during a call rejected plainly, no marker", rejected(on) and not marker(r[1])),
        ("flag on: prompt with a token during a call also rejected", rejected(on_tok)),
        ("flag on: subagent call not recorded", sub[:2] == (0, "")),
        ("flag on: PostToolUse clears the call", after_post[:2] == (0, "")),
        ("flag on: failed call stays recorded after PostToolUseFailure (prints nothing)", fail_out[:2] == (0, "") and rejected(after_fail)),
        ("flag on: PostToolBatch clears the failed call", after_batch[:2] == (0, "")),
        ("flag on: Interrupt clears all calls", cleared["Interrupt"]),
        ("flag on: Stop clears all calls", cleared["Stop"]),
        ("flag on: SessionStart clears all calls", cleared["SessionStart"]),
    ]
    for name, ok in rcases:
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'}  guard ({n}) reject during tools: {name}")

# Drift: every output the hook can emit must pass the guard's own output check (its grep pattern),
# or each hit would halt as bad-output.
PAT = re.search(r"grep -q '([^']*)' \"\$D/out\"", open(GUARD).read()).group(1)
drift = [
    ("PostToolUse hit", direct(tool("d-hit", "pw " + T))),
    ("PostToolUse propagated", direct(tool("prop", "x"))),
    ("PostToolUse hook-error", direct(tool("d-err", "x"), token_file="/nonexistent")),
    ("Stop", direct(stop("prop"))),
    ("SubagentStop", direct({**stop("prop"), "hook_event_name": "SubagentStop"})),
    ("UserPromptSubmit block", direct(prompt("prop"), flag="1")),
    ("UserPromptSubmit token, flag off", direct(prompt("d-up", "pw " + T))),
    ("PostToolBatch", direct(batch("d-bt", "pw " + T))),
    ("PreToolUse Monitor deny", direct(pre("d-pre", agent_id="a1"))),
]
for name, out in drift:
    ok = out.count("\n") == 1 and subprocess.run(["grep", "-q", PAT], input=out, text=True).returncode == 0
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  guard check accepts {name}" + ("" if ok else f": {out[:60]!r} !~ {PAT!r}"))
sys.exit(1 if fails else 0)
