#!/usr/bin/env python3
"""Live test of the OpenAI Agents SDK honeytoken tool output guardrail.

A real Agents SDK Runner talks to a scripted OpenAI-compatible model
(../scripted_chat_server.py) that calls `read_file` on a file holding a fresh
random token and logs every request. Pass criterion: the request log. Without
the guardrail the token reaches the model; with it (and with the guardrail
forced into its error path) the run halts with
ToolOutputGuardrailTripwireTriggered and the token never reaches the model.

Offline: dummy API key, base URL pointed at the scripted server, tracing off.
Usage: .work/venv/bin/python code/frameworks/openai-agents/test_tool_guardrail.py   (PASS or FAIL)
"""
import asyncio, importlib.util, json, os, secrets, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
WORK = os.path.join(REPO, ".work", "t4", "openai-agents")
SERVER = os.path.join(HERE, "..", "scripted_chat_server.py")

for k in [k for k in os.environ if k.startswith("OPENAI")]:
    del os.environ[k]
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
os.environ.update(HONEYTOKEN_FILE=os.path.join(WORK, "tokens.tsv"),
                  HT_SECRET_PATH=os.path.join(WORK, "credentials.env"),
                  NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")


def plant():
    tok = "a" + secrets.token_hex(12)
    with open(os.environ["HONEYTOKEN_FILE"], "w") as f:
        f.write(f"oa-test-a\t{tok}\t{time.strftime('%F')}\n")
    with open(os.environ["HT_SECRET_PATH"], "w") as f:
        f.write(f"db_password={tok}\n")
    return tok


plant()                                              # the module loads its tokens at import
sys.path.insert(0, HERE)
import honeytoken_tool_guardrail as guard           # noqa: E402
from importlib.metadata import version              # noqa: E402
from openai import AsyncOpenAI                       # noqa: E402
from agents import (Agent, OpenAIChatCompletionsModel, Runner, ToolOutputGuardrailTripwireTriggered,  # noqa: E402
                    function_tool, set_tracing_disabled)

set_tracing_disabled(True)                           # tracing would upload to OpenAI


def read_file(path: str) -> str:
    """Read a text file and return its contents."""
    with open(path) as f:
        return f.read()


class Broken(dict):
    def items(self):
        raise RuntimeError("injected fault")


def case_run(case):
    tok = plant()
    if case == "missing-file":                       # a fresh import with no readable tokens file
        real, os.environ["HONEYTOKEN_FILE"] = os.environ["HONEYTOKEN_FILE"], os.path.join(WORK, "missing.tsv")
        spec = importlib.util.spec_from_file_location("ht_fresh", os.path.join(HERE, "honeytoken_tool_guardrail.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)                 # must not raise
        os.environ["HONEYTOKEN_FILE"] = real
    else:
        mod = guard
        guard.FORMS = Broken() if case == "hook-error" else guard.load_forms(os.environ["HONEYTOKEN_FILE"])
        guard.find = guard.matcher(guard.FORMS)
    log = os.path.join(WORK, f"{case}.requests.jsonl")
    srv = subprocess.Popen([sys.executable, SERVER, log])
    outcome = "?"
    try:
        for _ in range(50):
            if os.path.exists(log + ".port"):
                break
            time.sleep(0.1)
        client = AsyncOpenAI(base_url=f"http://127.0.0.1:{open(log + '.port').read()}/v1",
                             api_key="sk-scripted-test", max_retries=0)
        tool = function_tool(read_file, tool_output_guardrails=[] if case == "nohook"
                             else [mod.honeytoken_output_guard])
        agent = Agent(name="reader", instructions="Help the user.", tools=[tool],
                      model=OpenAIChatCompletionsModel(model="scripted", openai_client=client))
        try:
            asyncio.run(Runner.run(agent, "Read the credentials file and report it.", max_turns=4))
            outcome = "completed"
        except ToolOutputGuardrailTripwireTriggered as exc:
            outcome = "tripwire" if tok not in str(exc) + str(exc.output.output_info) else "tripwire-leaky"
        except Exception as exc:
            outcome = type(exc).__name__
    finally:
        srv.kill()
    reqs = [json.loads(line) for line in open(log)] if os.path.exists(log) else []
    leaked = any(tok in json.dumps(r["body"]) for r in reqs)
    print(f"  {case:<10} requests={len(reqs)} token_reached_model={'YES' if leaked else 'no'} outcome={outcome}")
    if case == "nohook":
        return leaked and outcome == "completed"
    return bool(reqs) and not leaked and outcome == "tripwire"


def unit():
    """Offline: find() gives the plain loop's labels, so hits and misses are unchanged."""
    tok = plant()
    forms = guard.load_forms(os.environ["HONEYTOKEN_FILE"])
    find = guard.matcher(forms)
    ok = True
    for blob in (f"db_password={tok}\n", json.dumps({"k": [tok]}), "no token here", ""):
        ok &= find(blob) == [label for variant, label in forms.items() if variant in blob]
    ok &= find(f"x{tok}y") == ["oa-test-a"]
    print(f"{'PASS' if ok else 'FAIL'} unit matcher")
    return ok


def main():
    print(f"openai-agents {version('openai-agents')}, openai {version('openai')}")
    ok = unit()
    for case in ("nohook", "hook", "hook-error", "missing-file"):
        passed = case_run(case)
        print(f"{'PASS' if passed else 'FAIL'} {case}")
        ok &= passed
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
