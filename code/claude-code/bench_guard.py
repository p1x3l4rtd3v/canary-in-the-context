"""Benchmark: the hook run directly against the same hook run through honeytoken_guard.sh.

Every measurement is a fresh process, end to end (shell start, temp files, interpreter start,
token load, scan, output check). Inputs: a small Bash hit and miss with 10 tokens, a 4 MB benign
Bash output (miss and hit) with 10 and with 10,000 tokens, and a PostToolBatch input carrying the
4 MB output with 10,000 tokens. The guard runs under dash (if installed) and /bin/sh; the output
must be identical to the direct run. Median of N runs (default 15; a third of that for 10,000
tokens). Standard library only.

Run: python3 code/claude-code/bench_guard.py [N]
"""
import json, os, random, re, secrets, shutil, statistics, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK, GUARD = os.path.join(HERE, "honeytoken_posttooluse.py"), os.path.join(HERE, "honeytoken_guard.sh")
N = int(sys.argv[1]) if len(sys.argv) > 1 else 15
d = tempfile.mkdtemp()
rnd = random.Random(1)


def tokens(n):
    p = os.path.join(d, f"t{n}.tsv")
    with open(p, "w") as f:
        for i in range(n):
            f.write(f"ht-x-{i}\ta{secrets.token_hex(12)}\t2026-12-16\n")
    return p


def tool(s):
    return json.dumps({"session_id": "b" + secrets.token_hex(4), "hook_event_name": "PostToolUse", "tool_name": "Bash",
                       "tool_response": {"stdout": s, "stderr": "", "interrupted": False, "isImage": False}})


def batch(s):
    return json.dumps({"session_id": "b" + secrets.token_hex(4), "hook_event_name": "PostToolBatch", "tool_calls": [
        {"tool_name": "Bash", "tool_input": {"command": "cat f"}, "tool_use_id": "t0", "tool_response": s}]})


t10, t10k = tokens(10), tokens(10_000)
tok10, tok10k = open(t10).readline().split("\t")[1], open(t10k).readlines()[-1].split("\t")[1]
big = " ".join(rnd.choice(["INFO", "GET", "200", secrets.token_hex(8)]) for _ in range(4_000_000 // 9))[:4_000_000]
cases = [("small miss", t10, tool("hello")), ("small hit", t10, tool("x " + tok10)),
         ("4 MB miss, 10 tokens", t10, tool(big)), ("4 MB hit, 10 tokens", t10, tool(big + tok10)),
         ("4 MB miss, 10k tokens", t10k, tool(big)),
         ("4 MB hit, 10k tokens", t10k, tool(big[:2_000_000] + tok10k + big[2_000_000:])),
         ("4 MB batch miss, 10k", t10k, batch(big)), ("4 MB batch hit, 10k", t10k, batch(big + tok10k))]


def configured(tf):
    """A copy of the guard with its deployment values set for this run."""
    src = open(GUARD).read()
    for k, v in (("PY", sys.executable), ("HOOK", HOOK), ("HONEYTOKEN_FILE", tf),
                 ("HONEYTOKEN_STATE_DIR", os.path.join(d, "state"))):
        src = re.sub(rf"^{k}=\S*", f"{k}='{v}'", src, count=1, flags=re.M)
    path = tf + ".guard.sh"
    with open(path, "w") as f:
        f.write(src)
    return path


shells = list(dict.fromkeys(filter(None, (shutil.which("dash"), "/bin/sh"))))
runners = [("direct", lambda tf: [sys.executable, "-I", HOOK])] + [
    (os.path.basename(s), lambda tf, s=s: [s, configured(tf)]) for s in shells]


def timed(cmd, data, tf):
    env = {**os.environ, "HONEYTOKEN_FILE": tf, "HONEYTOKEN_STATE_DIR": os.path.join(d, "state")}
    t0 = time.perf_counter()
    r = subprocess.run(cmd, input=data, capture_output=True, text=True, env=env)
    return time.perf_counter() - t0, r.stdout


print(f"{'case':24s}" + "".join(f"{n:>10s}" for n, _ in runners) + f"   (median ms of {N}; output identical)")
for name, tf, data in cases:
    n = N if "10k" not in name else max(5, N // 3)
    med, outs = [], set()
    for _, make in runners:
        cmd = make(tf)
        runs = [timed(cmd, data, tf) for _ in range(n)]
        med.append(statistics.median(r[0] for r in runs) * 1000)
        outs.update(r[1] for r in runs)
    print(f"{name:24s}" + "".join(f"{m:10.1f}" for m in med) + f"   {'yes' if len(outs) == 1 else 'NO'}")
shutil.rmtree(d)
