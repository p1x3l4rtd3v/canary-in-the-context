#!/bin/bash
# Live test: a LiteLLM guardrail on a real LiteLLM proxy with a mock model (no API key needed).
# Usage: tests/live/litellm_live.sh [config.yaml|config_content_filter.yaml]
#   config.yaml: the custom HoneytokenHalt guardrail, port 4111, denial must carry HONEYTOKEN_READ.
#   config_content_filter.yaml: the built-in litellm_content_filter, port 4112, denial must carry
#   the pattern name; its regex sees only the raw value, so the base64 case is a KNOWN miss
#   (CHANGED, exit unaffected, if the filter starts blocking it).
# Needs: pip install "litellm[proxy]"   (scripts/setup.sh does this)
source "$(dirname "$0")/common.sh"
command -v litellm >/dev/null || { echo "litellm not found (pip install 'litellm[proxy]')"; exit 2; }
CONFIG=${1:-config.yaml}
case "$CONFIG" in
  config.yaml) PORT=4111; MARKER=HONEYTOKEN_READ; KNOWN= ;;
  config_content_filter.yaml) PORT=4112; MARKER=ht-prod-sandbox-a0; KNOWN="token base64 in tool result" ;;
  *) echo "unknown config $CONFIG"; exit 2 ;;
esac
printf 'gw-test-a\tHT_EXAMPLE_PLACEHOLDER_9f3a\t%s\n' "$(date +%F)" > "$CFG/gw_tokens.tsv"
PLOG="$CFG/litellm_${CONFIG%.yaml}.log"
echo "litellm $("$(dirname "$(command -v litellm)")/python" -c "import importlib.metadata as m; print(m.version('litellm'))"), config $CONFIG"
( cd "$REPO/code/litellm" && HONEYTOKEN_FILE="$CFG/gw_tokens.tsv" NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
    exec litellm --config "$CONFIG" --port $PORT > "$PLOG" 2>&1 ) & SRV=$!
trap 'pkill -f "litellm --config $CONFIG --port $PORT" 2>/dev/null; kill $SRV 2>/dev/null' EXIT
UP=
for i in $(seq 1 60); do
  curl -s --noproxy '*' -o /dev/null "http://127.0.0.1:$PORT/health/liveliness" && { UP=1; break; }
  kill -0 $SRV 2>/dev/null || break
  sleep 2
done
[[ -n "$UP" ]] || { echo "FAIL  proxy did not start; last log lines:"; tail -5 "$PLOG" | sed 's/^/    /'; exit 1; }
HT_GATEWAY_PORT=$PORT HT_BLOCK_MARKER=$MARKER HT_KNOWN_MISS="$KNOWN" python3 "$REPO/code/litellm/test_gateway.py"; RC=$?
echo "    proxy log lines containing the token value: $(grep -c HT_EXAMPLE_PLACEHOLDER "$PLOG")"
exit $RC
