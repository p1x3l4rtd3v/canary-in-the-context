#!/bin/bash
# Generates honeytokens as a TSV of label, value, date (the format all three integrations read).
# Usage: code/tools/gen_tokens.sh <environment> <placement> [count] [first-index] >> tokens.tsv
# Example: code/tools/gen_tokens.sh prod k8s-billing 3 >> /etc/honeytoken/tokens.tsv
#
# Values: one varied leading letter + 24 lowercase hex characters from a CSPRNG. This alphabet
# survives JSON, YAML, shell quoting and URL encoding unchanged, and avoids the characters the
# anthropics/honeytokens README forbids (" \ / < > &). Keep the file unreadable by the agent.
set -eu
ENVIRONMENT=${1:?environment}; PLACEMENT=${2:?placement}; COUNT=${3:-3}; FIRST=${4:-0}   # rotate_tokens.py sets FIRST
LEADS=(a m z c q h k t w e)
for i in $(seq "$FIRST" $((FIRST + COUNT - 1))); do
  lead=${LEADS[$((i % ${#LEADS[@]}))]}
  printf '%s\t%s%s\t%s\n' "ht-$ENVIRONMENT-$PLACEMENT-$lead$i" "$lead" "$(openssl rand -hex 12)" "$(date +%F)"
done
