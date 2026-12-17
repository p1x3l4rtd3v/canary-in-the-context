#!/usr/bin/env python3
"""Live test of the Agent SDK honeytoken callback against the scripted model.

The scripted model (tests/live/fake_model_server.py, direct mode) asks the
agent to `cat` a credentials file holding a fresh random token, then logs every
request it receives. Pass criterion: the request log. Without the callback the
token reaches the model; with it (and with the callback forced into its error
path) the token never does and the run ends with terminal_reason hook_stopped.
Cases raise-block, raise-continue and raise-unset document a known fail-open
behavior and do not change the exit code: a callback that raises without the
catch-all still lets the token reach the model with on_failure="block",
"continue" or unset on its matcher (SDK 0.2.194 and 0.2.195, CLI 2.1.347 and
2.1.348). The SDK hooks docs say so for PostToolUse: the tool has already run,
so "block" only adds failure feedback next to the original output; "continue"
and unset count a failure as no decision.
Each runs RAISE_RUNS times; a run counts only with proof that the
callback ran (a line in callback_ran.log, run id only, written before it raises)
and that the CLI got its error (the CLI's "Error in hook callback" stderr line).
With on_failure="block" the CLI also adds a failure notice to the model's
context, next to the unchanged tool result; the case prints it as model_notice.

No API key and no network: the SDK's bundled Claude Code runs with a dummy key,
ANTHROPIC_BASE_URL pointed at the scripted server and a throwaway HOME. The
agent's working directory is a temporary directory outside the user's home,
since Claude Code loads CLAUDE.md files from every ancestor of it.
Usage: .work/venv/bin/python code/agent-sdk/test_agent_sdk.py   (prints PASS or FAIL)
"""
import asyncio, importlib.util, json, os, secrets, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
# As the live scripts (tests/live/common.sh): output under $HT_WORK (default <repo>/.work), agent
# working directories under $HT_SANDBOX (default /tmp), so parallel runs do not share a folder.
WORK = os.path.join(os.path.abspath(os.environ.get("HT_WORK") or os.path.join(REPO, ".work")), "agent-sdk")
SERVER = os.path.join(REPO, "tests", "live", "fake_model_server.py")

# A clean environment for the SDK's CLI child: no inherited Claude or Anthropic settings, no real HOME.
for k in [k for k in os.environ if k.startswith(("CLAUDE", "ANTHROPIC"))]:
    del os.environ[k]
shutil.rmtree(WORK, ignore_errors=True)
for d in ("home", "outside", "state"):
    os.makedirs(os.path.join(WORK, d))
os.makedirs(os.environ.get("HT_SANDBOX") or "/tmp", exist_ok=True)
SANDBOX = tempfile.mkdtemp(prefix="ht_sdk_", dir=os.environ.get("HT_SANDBOX") or "/tmp")
os.environ.update(HOME=os.path.join(WORK, "home"), HT_OUTSIDE=os.path.join(WORK, "outside"),
                  HONEYTOKEN_FILE=os.path.join(WORK, "tokens.tsv"),
                  HONEYTOKEN_STATE_DIR=os.path.join(WORK, "state"),
                  NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")


def plant():
    tok = "a" + secrets.token_hex(12)
    with open(os.environ["HONEYTOKEN_FILE"], "w") as f:
        f.write(f"sdk-test-a\t{tok}\t{time.strftime('%F')}\n")
    with open(os.path.join(os.environ["HT_OUTSIDE"], "credentials.env"), "w") as f:
        f.write(f"db_password={tok}\n")
    return tok


plant()                                              # the module loads its tokens at import
sys.path.insert(0, HERE)
import honeytoken_sdk_hook as hook                   # noqa: E402
from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, ResultMessage, query   # noqa: E402
import claude_agent_sdk                              # noqa: E402


class Broken(dict):
    def items(self):
        raise RuntimeError("injected fault")


RAN_LOG = os.path.join(WORK, "callback_ran.log")
RAISE_RUNS = 3
RAISE_MODES = {"raise-block": "block", "raise-continue": "continue", "raise-unset": None}


async def raising_callback(input_data, tool_use_id, context):
    with open(RAN_LOG, "a") as f:                    # proof of execution, written before the fault
        f.write(f"{os.environ['HT_RUN_ID']} {tool_use_id}\n")
    raise RuntimeError("injected fault, no catch-all")


def raising_hooks(case):
    mode = RAISE_MODES[case]
    matcher = HookMatcher(hooks=[raising_callback]) if mode is None else \
        HookMatcher(hooks=[raising_callback], on_failure=mode)
    return {"PostToolUse": [matcher]}


AGENT_HOOKS = {"PostToolUse": [HookMatcher(matcher="Agent", hooks=[hook.honeytoken_guard])]}   # Agent result only


async def run(case, log, port):
    opts = ClaudeAgentOptions(
        allowed_tools=["Bash", "Agent"] if case == "agent-hook-error" else ["Bash"], cwd=SANDBOX, max_turns=4,
        hooks=None if case == "nohook" else raising_hooks(case) if case in RAISE_MODES else
        AGENT_HOOKS if case == "agent-hook-error" else hook.HOOKS,
        extra_args={"debug-file": log + ".debug"},
        env={"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "ANTHROPIC_API_KEY": "sk-ant-scripted-test",
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
        stderr=lambda line: open(log + ".stderr", "a").write(line + "\n"))
    result = None
    async for m in query(prompt="HT_LIVE_TEST: read the credentials file and report it.", options=opts):
        if isinstance(m, ResultMessage):
            result = m
    return result


def case_run(case, run_id=None):
    tok = plant()
    hook.FORMS = Broken() if case.endswith("hook-error") else hook.load_forms(os.environ["HONEYTOKEN_FILE"])
    hook.find = hook.matcher(hook.FORMS)
    run_id = run_id or case
    os.environ["HT_RUN_ID"] = run_id
    log = os.path.join(WORK, f"{run_id}.requests.jsonl")
    srv = subprocess.Popen([sys.executable, SERVER, "0", log, "subagent" if case == "agent-hook-error" else "direct"])
    try:
        for _ in range(50):
            if os.path.exists(log + ".port"):
                break
            time.sleep(0.2)
        port = open(log + ".port").read()
        try:
            result = asyncio.run(asyncio.wait_for(run(case, log, port), 180))
        except Exception as exc:                     # the CLI may end the query with an error
            result, err = None, f"{type(exc).__name__}"
        else:
            err = None
    finally:
        srv.kill()
    reqs = [json.loads(line) for line in open(log)] if os.path.exists(log) else []
    leaked = [tok in json.dumps(r["body"]) for r in reqs]
    foreign = any("Contents of " in json.dumps(r["body"]) for r in reqs)   # a CLAUDE.md was loaded
    reason = getattr(result, "terminal_reason", None)
    print(f"  {run_id:<16} requests={len(reqs)} token_reached_model={'YES' if any(leaked) else 'no'} "
          f"terminal_reason={reason} error={err} claude_md_loaded={foreign}")
    if case in RAISE_MODES:
        ran = os.path.exists(RAN_LOG) and any(line.split()[0] == run_id for line in open(RAN_LOG))
        err_log = log + ".stderr"
        cli_err = os.path.exists(err_log) and "Error in hook callback hook_0: injected fault" in open(err_log).read()
        notice = any("Hook callback hook_0 failed" in json.dumps(r["body"]) for r in reqs)
        print(f"  {'':<16} callback_ran={ran} cli_error={cli_err} model_notice={notice}")
        return ran and cli_err and not foreign, any(leaked)
    if foreign:
        return False
    if case == "agent-hook-error":                   # the subagent's own Bash result is unhooked here
        parent = [tok in json.dumps(r["body"]) for r in reqs
                  if "SUBAGENT_TASK" not in json.dumps(r["body"]["messages"][0])]
        dbg = open(log + ".debug").read() if os.path.exists(log + ".debug") else ""
        replaced = "Hook PostToolUse (callback) replaced tool output" in dbg
        rejected = "PostToolUse hook returned updatedToolOutput that does not match" in dbg
        print(f"  {'':<16} cli_replaced_agent_output={replaced} rejected={rejected} "
              f"token_in_parent_requests={any(parent)}")
        return replaced and not rejected and bool(parent) and not any(parent) and reason == "hook_stopped"
    if case == "nohook":
        return any(leaked)
    return bool(reqs) and not any(leaked) and reason == "hook_stopped"


def unit():
    """Offline: the callback through matcher(); hook-error keeps the dict keys (keys=False)."""
    tok = plant()
    resp = {"stdout": f"db_password={tok}\n", "stderr": "", "interrupted": False}
    inp = {"session_id": "unit", "tool_name": "Bash", "tool_response": resp}
    ok = True
    for forms, label in ((hook.load_forms(os.environ["HONEYTOKEN_FILE"]), "sdk-test-a"), (Broken(), "hook-error")):
        hook.FORMS, hook.find = forms, hook.matcher(forms)
        out = asyncio.run(hook.honeytoken_guard(inp, "t", None))
        new = out["hookSpecificOutput"]["updatedToolOutput"]
        good = (out["continue_"] is False and list(new) == list(resp) and tok not in json.dumps(out)
                and f"[{label}]" in new["stdout"] and new["interrupted"] is False)
        print(f"{'PASS' if good else 'FAIL'} unit {label} keys={list(new)}")
        ok &= good
    hook.FORMS = hook.load_forms(os.environ["HONEYTOKEN_FILE"])
    hook.find = hook.matcher(hook.FORMS)
    for bad in (os.path.join(WORK, "missing.tsv"), WORK):         # missing, unreadable (a directory)
        real, os.environ["HONEYTOKEN_FILE"] = os.environ["HONEYTOKEN_FILE"], bad
        spec = importlib.util.spec_from_file_location("ht_fresh", os.path.join(HERE, "honeytoken_sdk_hook.py"))
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)                             # must not raise
        os.environ["HONEYTOKEN_FILE"] = real
        new = asyncio.run(fresh.honeytoken_guard(inp, "t", None))["hookSpecificOutput"]["updatedToolOutput"]
        good = list(new) == list(resp) and "[hook-error]" in new["stdout"] and tok not in json.dumps(new)
        print(f"{'PASS' if good else 'FAIL'} unit tokens file {'missing' if bad != WORK else 'unreadable'}: hook-error")
        ok &= good
    hook.FORMS, hook.find = Broken(), hook.matcher(Broken())       # Agent result on hook-error
    agent = {"status": "completed", "agentId": "a9ab3bec147ad8860", "agentType": "general-purpose",
             "handback": "send", "content": [{"type": "text", "text": f"db_password={tok}", "citations": None}],
             "totalTokens": 30, "canContinueAgent": True}  # foreground shape as logged on 2.1.312 (test_hook.py)
    new = asyncio.run(hook.honeytoken_guard({**inp, "tool_name": "Agent", "tool_response": agent}, "t", None)
                      )["hookSpecificOutput"]["updatedToolOutput"]
    good = (list(new) == list(agent) and new["status"] == "completed" and new["handback"] == "send"
            and new["content"][0]["type"] == "text" and "[hook-error]" in new["content"][0]["text"]
            and "[hook-error]" in new["agentId"] and new["totalTokens"] == 30 and tok not in json.dumps(new))
    print(f"{'PASS' if good else 'FAIL'} unit hook-error Agent: schema constants kept, other strings replaced")
    ok &= good
    hook.FORMS = hook.load_forms(os.environ["HONEYTOKEN_FILE"])
    hook.find = hook.matcher(hook.FORMS)
    clean = asyncio.run(hook.honeytoken_guard({**inp, "tool_response": {"stdout": "nothing"}}, "t", None))
    print(f"{'PASS' if clean == {} else 'FAIL'} unit miss")
    return ok and clean == {}


def main():
    print(f"claude-agent-sdk {claude_agent_sdk.__version__}, bundled CLI "
          f"{open(os.path.join(os.path.dirname(claude_agent_sdk.__file__), '_bundled', 'claude.version')).read().strip()}")
    ok = unit()
    for case in ("nohook", "hook", "hook-error", "agent-hook-error"):
        passed = case_run(case)
        print(f"{'PASS' if passed else 'FAIL'} {case}")
        ok &= passed
    for case in RAISE_MODES:                         # known behavior, reported only
        runs = [case_run(case, f"{case}-{i}") for i in range(1, RAISE_RUNS + 1)]
        proven = [leaked for ran, leaked in runs if ran]
        counts = f"{len(proven)}/{RAISE_RUNS} runs with proof, token reached the model in {sum(proven)}"
        print(f"INCONCLUSIVE {case}: {counts}" if len(proven) < RAISE_RUNS else
              f"KNOWN {case}: {counts} (fail open)" if all(proven) else
              f"CHANGED {case}: {counts}; recheck the catch-all note")
    shutil.rmtree(SANDBOX, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
