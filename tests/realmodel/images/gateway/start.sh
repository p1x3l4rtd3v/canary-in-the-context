#!/bin/sh
# Gateway container: LiteLLM on 127.0.0.1:4001 (reachable only inside this container), then the
# front filter on 0.0.0.0:4000. /gw holds the cell's config.yaml, front.json and tokens.tsv (read-only
# volume); /log the logs. The upstream key arrives only as UPSTREAM_API_KEY in this container's
# environment. Outbound traffic goes through the egress proxy (HTTP(S)_PROXY).
cd /opt/gw || exit 1
export HOME=/tmp HONEYTOKEN_FILE=/gw/tokens.tsv LITELLM_LOCAL_MODEL_COST_MAP=True LITELLM_TELEMETRY=False \
       DISABLE_AIOHTTP_TRANSPORT=True AIOHTTP_TRUST_ENV=True NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
litellm --config /gw/config.yaml --host 127.0.0.1 --port 4001 > /log/litellm.log 2>&1 &
i=0
until python3 -c 'import urllib.request as u; u.urlopen(u.Request("http://127.0.0.1:4001/health/liveliness"), timeout=2)' 2>/dev/null; do
  i=$((i + 1)); [ $i -gt 120 ] && { echo "litellm did not start" >&2; exit 1; }
  sleep 1
done
exec python3 /opt/gw/front.py /gw/front.json /log/front.jsonl
