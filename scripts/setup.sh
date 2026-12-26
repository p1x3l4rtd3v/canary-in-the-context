#!/bin/bash
# Installs the test and build dependencies into the repo-local .work directory.
# Usage: scripts/setup.sh
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"; cd "$REPO"
mkdir -p .work/node
echo "== Python packages (into .work/venv)"
[[ -x .work/venv/bin/python ]] || python3 -m venv .work/venv
# opentelemetry-api is pinned: 1.46.1 next to sdk 1.45.2 stops the LiteLLM proxy from starting.
.work/venv/bin/pip install --quiet "litellm[proxy]==1.113.5" "opentelemetry-api==1.45.2" \
  claude-agent-sdk==0.2.194 openai-agents==0.27.0 matplotlib==3.11.2 markdown==3.11.4 pillow==13.0.0
echo "== pi coding agent and mermaid (into .work/node)"
# pi 1.10.0 declares Node >=22.19 and was tested on 22.17. Below Node 22 the legacy-node20 tag is used.
PI_VERSION=1.10.0
NODE_OK=$(node -p 'const [a,b]=process.versions.node.split(".").map(Number); a>22||(a===22&&b>=19) ? "yes" : a===22 ? "untested" : "legacy"')
case "$NODE_OK" in
  untested) echo "note: Node $(node --version) is below pi $PI_VERSION's declared minimum (22.19); it ran on 22.17" ;;
  legacy)   PI_VERSION=0.74.2
            echo "note: Node $(node --version) is too old for pi 1.10.0; installing $PI_VERSION (legacy-node20). The guide's pi results are from 1.10.0." ;;
esac
npm install --ignore-scripts --silent --cache .work/npm-cache --prefix .work/node \
  "@earendil-works/pi-coding-agent@$PI_VERSION" mermaid@11.17.2
echo "== Claude Code CLI: $(command -v claude >/dev/null && claude --version || echo 'not found, install it separately')"
echo "done. Next: tests/run_all.sh"
