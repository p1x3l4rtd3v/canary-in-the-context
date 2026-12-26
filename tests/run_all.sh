#!/bin/bash
# Runs every test that can run on this machine. Missing tools are reported as SKIP.
# Usage: tests/run_all.sh [--unit-only]
REPO="$(cd "$(dirname "$0")/.." && pwd)"; cd "$REPO"
[[ -d .work/venv/bin ]] && PATH="$REPO/.work/venv/bin:$PATH"
echo "== unit: Claude Code hook (synthetic shapes)"
python3 code/claude-code/test_hook.py || FAIL=1
echo; echo "== unit: matcher, three copies against the plain loop (differential)"
python3 code/tools/test_matcher.py || FAIL=1
echo; echo "== unit: token rotation"
python3 code/tools/test_rotate.py || FAIL=1
[[ "${1:-}" = "--unit-only" ]] && exit ${FAIL:-0}

echo; echo "== live: Claude Code"
if command -v claude >/dev/null; then
  for m in direct subagent background; do for h in nohook hook; do bash tests/live/claude_code_live.sh $m $h || FAIL=1; done; done
  bash tests/live/claude_code_live.sh background hook block-prompts || FAIL=1   # HONEYTOKEN_BLOCK_PROMPTS=1
  for h in nohook hook; do bash tests/live/claude_code_live.sh fail $h || FAIL=1; done   # failed tool call
  for h in nohook hook; do bash tests/live/claude_code_live.sh mcp-bg $h || FAIL=1; done   # late MCP result
  for h in nohook hook; do bash tests/live/claude_code_live.sh monitor-sub $h || FAIL=1; done   # subagent Monitor
  for c in nohit guard-missing guard-hang guard-repaired guard-absent project-disable locked prefix-lock marker-pipe; do
    bash tests/live/claude_code_live.sh direct hook $c || FAIL=1
  done
else echo "SKIP (claude CLI not installed)"; fi

echo; echo "== live: Claude Agent SDK and OpenAI Agents SDK"
if python3 -c "import claude_agent_sdk, agents" 2>/dev/null; then
  python3 code/agent-sdk/test_agent_sdk.py || FAIL=1
  python3 code/frameworks/openai-agents/test_tool_guardrail.py || FAIL=1
else echo "SKIP (SDKs not installed; run scripts/setup.sh)"; fi

echo; echo "== live: pi"
if [[ -x "${PI_BIN:-.work/node/node_modules/.bin/pi}" ]]; then
  for m in direct subagent; do for h in nohook hook; do bash tests/live/pi_live.sh $h $m || FAIL=1; done; done
else echo "SKIP (pi not installed; run scripts/setup.sh)"; fi

echo; echo "== live: omp"
if command -v omp >/dev/null || [[ -n "${OMP_BIN:-}" ]]; then
  for m in direct subagent background eval eval-tool eval-helper mcp bash-bg; do
    for h in nohook hook; do bash tests/live/omp_live.sh $h $m || FAIL=1; done; done
  for c in "direct resume" "bash-bg resume" "direct hook-error" "direct fault-result"; do
    bash tests/live/omp_live.sh hook $c || FAIL=1; done   # $c unquoted on purpose
else echo "SKIP (omp not installed)"; fi

echo; echo "== live: LiteLLM gateway"
if command -v litellm >/dev/null; then
  bash tests/live/litellm_live.sh || FAIL=1
  echo; echo "== live: LiteLLM built-in litellm_content_filter"
  bash tests/live/litellm_live.sh config_content_filter.yaml || FAIL=1
else echo "SKIP (litellm not installed; run scripts/setup.sh)"; fi
exit ${FAIL:-0}
