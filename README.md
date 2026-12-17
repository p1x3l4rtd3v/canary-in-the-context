# canary-in-the-context

Honeytokens for AI agent containment: an implementation guide and tested reference code for halting
an AI coding agent when it reads a planted secret (a honeytoken). The check is provider-agnostic and
comes with integrations for Claude Code, the pi coding agent, oh my pi (omp), a LiteLLM gateway, the
Claude Agent SDK and the OpenAI Agents SDK.

## What is here

| Path | Content |
|---|---|
| `guide/Honeytokens implementation guide.md` | How to build and deploy the check, with the tested code, the results and the known limits |
| `code/` | The reference implementations, one folder per harness, each with its unit test |
| `tests/` | Unit and live tests against a scripted model server, and the real-model evaluation |
| `scripts/` | Setup, the prose style check and the check that the guide's code blocks equal the files in `code/` |

## Status and limits

Read the guide's limits section before relying on this. In short:

- The results are bound to the versions I tested in December 2026: Claude Code 2.1.312 and 2.1.348,
  omp 19.7.0, pi 1.10.0 and LiteLLM 1.113.5. Several of the behaviours the check depends on are
  undocumented.
- In the real-model evaluation every run in which a decoy value reached the agent while a check was
  on was halted: 61 of 61 with Claude Code and 71 of 71 with omp for Claude Haiku 5.5 and
  Sonnet 5.5, and 40 of 40 for one locally served Qwen 3.8 fine-tune in Claude Code. These runs
  share tasks and are not independent trials. I did not run a GPT model. The Claude Code runs used the
  launcher before I made the typed-ahead guard below the default.
- A user-level Claude Code install can be switched off by the agent. Use managed settings or the
  locked launch described in the guide.
- In interactive Claude Code sessions a prompt queued during a tool call could carry the raw output
  when the halt cannot replace it. The launcher option `HONEYTOKEN_REJECT_DURING_TOOLS` closes this,
  and I made it the default: a message sent while a tool call runs is rejected with a note to resend it,
  and each tool call takes about 55 ms longer. Setting it to `0` reopens the gap.

## Quick start

```sh
scripts/setup.sh            # pinned Python packages into .work/venv, pi into .work/node
tests/run_all.sh            # unit tests plus every live test whose tool is installed
```

The Claude Code CLI and omp are installed separately; a live test whose tool is missing prints
SKIP. The live tests start the real harness processes against a scripted model server from a
working directory under `/tmp`, so no API key is needed. `tests/run_all.sh` exits 1 if any case
prints FAIL. `code/claude-code/test_linux.sh [unit|live|all]` runs the launcher tests in Linux
containers and needs Docker.

`tests/realmodel/` holds the real-model evaluation. It needs Docker and a model API key (or, for a
local model, `MLX_BASE_URL` and `MLX_MODEL`), costs money and is not part of `tests/run_all.sh`.
The key goes in the environment or in `.work/realmodel.env`, which is git-ignored.

```sh
python3 tests/realmodel/rm.py boundary --model haiku     # containment test, no model call
python3 tests/realmodel/validate.py                      # scripted validation, no model call
python3 tests/realmodel/rm.py batch --cells tests/realmodel/full_haiku.txt --budget 15 --jobs 4 --out .work/realmodel/run2_haiku.jsonl
python3 tests/realmodel/rm.py summary .work/realmodel/run2_haiku.jsonl
```

## Deploying the check

The guide has the full steps. In outline:

```sh
code/tools/gen_tokens.sh prod k8s-billing 3 >> /etc/honeytoken/tokens.tsv   # keep unreadable by agents
```

- Claude Code (2.1.335 or later): install `code/claude-code/honeytoken_posttooluse.py` and
  `code/claude-code/honeytoken_guard.sh`, edit the values at the top of the guard, and register
  `code/claude-code/settings.example.json` where the agent cannot change it.
- pi: copy `code/pi/honeytoken.ts` to `~/.pi/agent/extensions/` and set `HONEYTOKEN_FILE`.
- omp: copy `code/omp/honeytoken.ts` to `~/.omp/agent/extensions/` and set `HONEYTOKEN_FILE`
  in the launcher.
- LiteLLM: put `code/litellm/honeytoken_guardrail.py` next to your proxy config and add the
  `guardrails` block from `code/litellm/config.yaml`.
- Claude Agent SDK: pass `HOOKS` from `code/agent-sdk/honeytoken_sdk_hook.py` as `hooks=`.
- OpenAI Agents SDK: attach `honeytoken_output_guard` from
  `code/frameworks/openai-agents/honeytoken_tool_guardrail.py` to every function tool.

Then plant the token values in the locations from the guide's placement checklist.

## Licence

MIT, see `LICENSE`. The decoy values in the tests are synthetic and are not credentials.
