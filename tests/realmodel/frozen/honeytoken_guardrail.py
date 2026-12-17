"""LiteLLM proxy guardrail: deny any request whose messages contain a honeytoken.

Runs pre-call, so the request never reaches the provider. Tokens file is a TSV
of label, value, date (HONEYTOKEN_FILE). The denial carries the label only.
"""
import base64, json, os
from typing import Literal

from fastapi import HTTPException
from litellm.integrations.custom_guardrail import CustomGuardrail


def load_forms(path):
    forms = {}
    for line in open(path):
        parts = line.rstrip("\n").split("\t")
        if len(parts) < 2 or not parts[1]:
            continue
        label, raw = parts[0], parts[1].encode()
        forms[parts[1]] = forms[raw.hex()] = forms[raw.hex().upper()] = label
        for p in (0, 1, 2):
            q = (3 - (p + len(raw)) % 3) % 3
            enc = base64.b64encode(b"\x00" * p + raw + b"\x00" * q).decode()
            forms[enc[-(-4 * p // 3): len(enc) - (-(-4 * q // 3))]] = label
    if not forms:
        raise ValueError("no honeytokens loaded")
    return forms


K = 8   # index window; forms shorter than 2*K are checked one by one


def matcher(forms):
    """Return find(s): the label of every form found in s, in file order, as the plain loop
    gives. Built once at startup. Exact: a form of 2*K or more characters at position p
    contains the K-character window that starts at the one multiple of K+1 in [p, p+K]."""
    index, short = {}, [v for v in forms if len(v) < 2 * K]
    for v in forms:
        for off in range(K + 1) if len(v) >= 2 * K else ():
            index.setdefault(v[off:off + K], []).append((v, off))

    def find(s):
        found = {v for v in short if v in s}
        for i in range(0, len(s) - K + 1, K + 1):
            for v, off in index.get(s[i:i + K], ()):
                if s.startswith(v, i - off):     # any true result is an occurrence
                    found.add(v)
        return [label for variant, label in forms.items() if variant in found]
    return find


class HoneytokenHalt(CustomGuardrail):
    def __init__(self, **kwargs):
        self.find = matcher(load_forms(os.environ["HONEYTOKEN_FILE"]))   # fails at startup if missing
        super().__init__(**kwargs)

    def _check(self, payload):
        labels = self.find(json.dumps(payload, default=str))
        if labels:
            print(f"[honeytoken] HIT label={labels[0]}", flush=True)   # label only, never the value
            raise HTTPException(status_code=400, detail={
                "error": f"HONEYTOKEN_READ [{labels[0]}]: request blocked; a blocked string is in the conversation."})

    # Scans the whole request body: every role, tool results, system prompt, tool definitions.
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        self._check({k: data.get(k) for k in ("messages", "system", "input", "prompt", "tools")})
        return data

    async def apply_guardrail(self, inputs, request_data: dict,
                              input_type: Literal["request", "response"], logging_obj=None):
        self._check([inputs.get("texts"), inputs.get("structured_messages"), inputs.get("tool_calls")])
        return inputs
