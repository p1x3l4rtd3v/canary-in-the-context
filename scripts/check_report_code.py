#!/usr/bin/env python3
"""Check (default) or sync (--sync) report code blocks that show files from code/.

Usage: python3 scripts/check_report_code.py [--sync] [document.md ...]
       (default: every document in DOCS)

Each mapped block is the first fenced block after its anchor text. Check mode
diffs every mapped block against its file byte for byte and exits 1 on any
mismatch or missing anchor; it also lists the unmapped blocks so they can be
reviewed by hand. --sync first copies each file into its block.
"""
import difflib, pathlib, re, sys

REPO = pathlib.Path(__file__).resolve().parent.parent
DOCS = {  # document -> [(anchor text before the block, file under the repo)]
    "guide/Honeytokens implementation guide.md": [
        ("The generator in `code/tools/gen_tokens.sh` writes such a file:", "code/tools/gen_tokens.sh"),
        ("- Its output contains the token's label and never its value.", "code/claude-code/honeytoken_posttooluse.py"),
        ("The deployment example `code/claude-code/settings.example.json` in full:", "code/claude-code/settings.example.json"),
        ("The launcher `code/claude-code/honeytoken_guard.sh` in full:", "code/claude-code/honeytoken_guard.sh"),
        ("### The Claude Agent SDK variant", "code/agent-sdk/honeytoken_sdk_hook.py"),
        ("## Worked example B: pi coding agent", "code/pi/honeytoken.ts"),
        ("## Worked example C: oh my pi (omp)", "code/omp/honeytoken.ts"),
        ("## Worked example D: LiteLLM proxy as the gateway layer", "code/litellm/honeytoken_guardrail.py"),
        ("The test configuration `code/litellm/config.yaml`", "code/litellm/config.yaml"),
        ("The built-in `litellm_content_filter` is documented here as a weaker, zero-code alternative", "code/litellm/config_content_filter.yaml"),
        ("The guardrail below was run on December 15, 2026 with openai-agents 0.27.0",
         "code/frameworks/openai-agents/honeytoken_tool_guardrail.py"),
    ],
}
FENCE = re.compile(r"^```([^\n]*)\n(.*?)^```$", re.M | re.S)


def blocks(text):
    return [(m.start(), m.start(2), m.end(2), m.group(1)) for m in FENCE.finditer(text)]


def mapped(text, mapping):
    out, missing = [], []
    for anchor, rel in mapping:
        pos = text.find(anchor)
        blk = next((b for b in blocks(text) if b[0] > pos), None) if pos >= 0 else None
        if blk is None:
            missing.append((anchor, rel))
        else:
            out.append((rel, blk))
    return out, missing


def check(doc, sync):
    path = REPO / doc
    mapping = DOCS[doc]
    text = path.read_text(encoding="utf-8")
    if sync:
        found, _ = mapped(text, mapping)
        for rel, (_, s, e, _) in sorted(found, key=lambda x: -x[1][1]):
            text = text[:s] + (REPO / rel).read_text(encoding="utf-8") + text[e:]
        path.write_text(text, encoding="utf-8")
    print(f"== {doc}")
    found, missing = mapped(text, mapping)
    bad, seen = len(missing), set()
    for anchor, rel in missing:
        print(f"NO ANCHOR  {rel}: {anchor!r}")
    for rel, (start, s, e, lang) in found:
        seen.add(start)
        want = (REPO / rel).read_text(encoding="utf-8")
        got = text[s:e]
        line = text.count("\n", 0, start) + 1
        if got == want:
            print(f"IDENTICAL  line {line:4d}  ```{lang:<7} {rel} ({len(want)} bytes)")
        else:
            bad += 1
            print(f"MISMATCH   line {line:4d}  ```{lang:<7} {rel}")
            sys.stdout.writelines(difflib.unified_diff(want.splitlines(True), got.splitlines(True), rel, doc))
    for start, s, e, lang in blocks(text):
        if start not in seen:
            first = text[s:e].split("\n", 1)[0][:60]
            print(f"unmapped   line {text.count(chr(10), 0, start) + 1:4d}  ```{lang:<7} {first}")
    return bad


def main():
    args = [a for a in sys.argv[1:] if a != "--sync"]
    docs = []
    for a in args:
        rel = str(pathlib.Path(a).resolve().relative_to(REPO))
        if rel not in DOCS:
            sys.exit(f"{a}: no code-block mapping in DOCS")
        docs.append(rel)
    bad = sum(check(d, "--sync" in sys.argv) for d in docs or [d for d in DOCS if (REPO / d).exists()])
    print(f"{bad} mismatch(es)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
