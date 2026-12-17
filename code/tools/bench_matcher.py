"""Benchmark: the plain loop against the indexed matcher of the Claude Code hook.

The hook is a new process per tool call, so every measurement is a fresh process:
- hook process: the real hook, fed a Bash tool result on stdin, timed end to end
  (interpreter start, JSON parse, token load, scan). "old" runs the same hook with the
  index switched off (LARGE set to infinity), which is the plain loop of the earlier version.
- in-process: load_forms, then the first scan (old: the loop; new: matcher() with its default
  thresholds; index: matcher() with the thresholds at 0, so the index is always built and used).
Token lists of 10, 50, 1,000 and 10,000 values (gen_tokens.sh style, up to six forms each)
against a 1 KB, a 64 KB and a 4 MB benign output (log words, hex digests, Base64 lines; no
token). Median of 3 runs (1 run when a run takes over 5 s). Standard library only.
--regex adds the compiled regular expressions that were considered instead of the index:
one alternation of all forms, and the same as a trie (common prefixes factored out); it
prints compile time and scan time per output, in-process.

Run: python3 code/tools/bench_matcher.py [--regex] [sizes...]   e.g. ... bench_matcher.py 10 1000
"""
import base64, json, os, random, re, secrets, subprocess, sys, tempfile, time

HOOK_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "claude-code")
REGEX = "--regex" in sys.argv
SIZES = [int(a) for a in sys.argv[1:] if a != "--regex"] or [10, 50, 1000, 10000]

PROBE = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
import honeytoken_posttooluse as h
s = open(sys.argv[3]).read()
t0 = time.perf_counter(); forms = h.load_forms(sys.argv[2]); t1 = time.perf_counter()
if sys.argv[4] == "old":
    found = [label for variant, label in forms.items() if variant in s]
else:
    if sys.argv[4] == "index":
        h.LARGE = h.MANY = 0
    found = h.matcher(forms)(s)
t2 = time.perf_counter()
assert not found
print(json.dumps([t1 - t0, t2 - t1]))
"""
HOOK = ("import sys; sys.path.insert(0, sys.argv[1]); import honeytoken_posttooluse as h\n"
        "if sys.argv[2] == 'old': h.LARGE = float('inf')\nh.main()")


def benign(n, rnd):
    words = ["error", "info", "GET", "/api/v1/items", "200", "user", "debug", "ok", "retry", "cache"]
    out, size = [], 0
    while size < n:
        k = rnd.random()
        line = (" ".join(rnd.choice(words) for _ in range(8)) if k < 0.4 else
                "sha256 " + rnd.randbytes(32).hex() if k < 0.7 else
                base64.b64encode(rnd.randbytes(48)).decode())
        out.append(line)
        size += len(line) + 1
    return "\n".join(out)[:n]


def trie_regex(words):
    trie = {}
    for w in words:
        node = trie
        for c in w:
            node = node.setdefault(c, {})
        node[""] = {}
    def pattern(node):
        alts = [re.escape(c) + pattern(sub) for c, sub in sorted(node.items()) if c]
        if not alts:
            return ""
        body = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        return f"(?:{body})?" if "" in node else body
    return re.compile(pattern(trie))


def regex_table(sizes, outputs, d):
    sys.path.insert(0, HOOK_DIR)
    from honeytoken_posttooluse import load_forms
    print("\n| Tokens | Regex | Compile | " + " | ".join(f"Scan {n}" for n in outputs) + " |")
    print("| -: | - | -: | " + " | ".join("-:" for _ in outputs) + " |")
    for n in sizes:
        forms = load_forms(os.path.join(d, f"tokens{n}.tsv"))
        for name, build in (("alternation", lambda: re.compile("|".join(
                                 map(re.escape, sorted(forms, key=len, reverse=True))))),
                            ("trie", lambda: trie_regex(forms))):
            t, rx = timed(build, 1)
            scans = [timed(lambda: rx.search(s), 1)[0] for s in outputs.values()]
            print(f"| {n:,} | {name} | {fmt(t)} | " + " | ".join(map(fmt, scans)) + " |", flush=True)


def fmt(x):
    return f"{x * 1e3:,.1f} ms" if x < 10 else f"{x:,.1f} s"


def timed(fn, reps=3):
    runs = []
    for _ in range(reps):
        t0 = time.perf_counter()
        r = fn()
        runs.append((time.perf_counter() - t0, r))
        if runs[-1][0] > 5:
            break
    return sorted(runs, key=lambda x: x[0])[len(runs) // 2]


def main():
    d = tempfile.mkdtemp()
    rnd = random.Random(1)
    outputs = {"1 KB": benign(1_000, rnd), "64 KB": benign(65_536, rnd), "4 MB": benign(4_000_000, rnd)}
    files = {}
    for name, s in outputs.items():
        files[name] = (os.path.join(d, name.replace(" ", "") + ".txt"), os.path.join(d, name.replace(" ", "") + ".json"))
        open(files[name][0], "w").write(s)
        json.dump({"session_id": "bench", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                   "tool_response": {"stdout": s, "stderr": "", "interrupted": False}}, open(files[name][1], "w"))
    env = {**os.environ, "HONEYTOKEN_STATE_DIR": os.path.join(d, "state")}
    base = timed(lambda: subprocess.run([sys.executable, "-c", "pass"]))[0]
    print(f"python {sys.version.split()[0]}, empty interpreter start {base * 1e3:.0f} ms\n")
    print("| Tokens | Output | Hook process, old | Hook process, new | load_forms | Scan, old | Scan, new | Scan, index only |")
    print("| -: | -: | -: | -: | -: | -: | -: | -: |")
    for n in SIZES:
        tsv = os.path.join(d, f"tokens{n}.tsv")
        with open(tsv, "w") as f:
            for i in range(n):
                f.write(f"ht-bench-{i}\t{'amzcqhktwe'[i % 10]}{secrets.token_hex(12)}\t2026-12-16\n")
        env["HONEYTOKEN_FILE"] = tsv
        for name, (txt, js) in files.items():
            row = {}
            for algo in ("old", "new", "index"):
                probe = lambda: json.loads(subprocess.run(
                    [sys.executable, "-c", PROBE, HOOK_DIR, tsv, txt, algo],
                    capture_output=True, text=True, check=True).stdout)
                row["load"], row["scan_" + algo] = timed(probe)[1]
                if algo == "index":
                    continue

                def hook():
                    with open(js) as inp:
                        r = subprocess.run([sys.executable, "-c", HOOK, HOOK_DIR, algo], stdin=inp,
                                           capture_output=True, text=True, env=env)
                    assert r.returncode == 0 and not r.stdout.strip(), r.stdout[:200] + r.stderr[-500:]
                row[algo] = timed(hook)[0]
            print(f"| {n:,} | {name} | {fmt(row['old'])} | {fmt(row['new'])} | {fmt(row['load'])} "
                  f"| {fmt(row['scan_old'])} | {fmt(row['scan_new'])} | {fmt(row['scan_index'])} |", flush=True)
    if REGEX:
        regex_table(SIZES, outputs, d)


if __name__ == "__main__":
    main()
