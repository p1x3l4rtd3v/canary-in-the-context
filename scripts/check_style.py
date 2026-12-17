#!/usr/bin/env python3
"""Checks a markdown file against my style rules.

Usage: python3 scripts/check_style.py [file.md ...]   (default: the guide)
Exit code 1 if any rule is violated. Code blocks are ignored.
"""
import re, sys, pathlib

REPO = pathlib.Path(__file__).resolve().parent.parent
DEFAULT = [REPO / "guide" / "Honeytokens implementation guide.md"]

RULES = [
    ("em or en dash", re.compile(r"[—–]")),
    ("bold markup", re.compile(r"\*\*(?!kwargs)")),
    ('"not X but Y" construction', re.compile(r"\bnot (?:just |only |merely )?[^.;,]{1,40}?,? but\b", re.I)),
    ('"not just / not only"', re.compile(r"\bnot (?:just|only|merely)\b", re.I)),
    ("process leakage", re.compile(r"\bthe notes\b|\bsubagent'?s? (?:notes|report)\b", re.I)),
]
QUOTE = re.compile(r'"([^"\n]{2,400})"')


def strip_code(text):
    return re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)


def check(path):
    text = strip_code(path.read_text(encoding="utf-8"))
    problems = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("|", "    ")):
            continue
        for name, rx in RULES:
            for m in rx.finditer(line):
                problems.append((lineno, name, line[max(0, m.start() - 40): m.end() + 40]))
        for m in QUOTE.finditer(line):
            q = m.group(1)
            if len(q.split()) >= 15 and not re.search(r"[`\[\]]", q):
                problems.append((lineno, "quotation of 15+ words", q[:90]))
    # paragraph length
    for i, para in enumerate(text.split("\n\n")):
        if not para.lstrip().startswith(("|", "#", "-", "!", "*")) and len(para.split()) > 260:
            problems.append(("para", f"paragraph of {len(para.split())} words", para[:80]))
    return problems


def main():
    files = [pathlib.Path(a) for a in sys.argv[1:]] or [f for f in DEFAULT if f.exists()]
    total = 0
    for f in files:
        probs = check(f)
        total += len(probs)
        print(f"{f.name}: {len(probs)} issue(s)")
        for lineno, name, ctx in probs:
            print(f"  line {lineno}: {name}: ...{ctx.strip()}...")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
