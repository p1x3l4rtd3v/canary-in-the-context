"""Test for rotate_tokens.py. Prints PASS or FAIL per case; exit 1 on any FAIL.

Run: python3 code/tools/test_rotate.py
"""
import os, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "claude-code"))
from honeytoken_posttooluse import load_forms, matcher   # noqa: E402

ROT, GEN = os.path.join(HERE, "rotate_tokens.py"), os.path.join(HERE, "gen_tokens.sh")
d = tempfile.mkdtemp()
TSV = os.path.join(d, "tokens.tsv")
with open(TSV, "w") as f:
    for env, place in (("prod", "k8s"), ("prod", "ci")):
        f.write(subprocess.run(["bash", GEN, env, place, "2"], capture_output=True, text=True, check=True).stdout)
os.chmod(TSV, 0o640)


def table():
    return [l.rstrip("\n").split("\t") for l in open(TSV)]


def rot(*args):
    return subprocess.run([sys.executable, ROT, *args], capture_output=True, text=True)


def values():
    return [r[1] for r in table()]


def detects(value):
    return bool(matcher(load_forms(TSV))(f"output {value} end"))


fails = 0
def check(name, ok):
    global fails
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}")


old_rows = table()
old = {r[0]: r[1] for r in old_rows}
old_k8s = [l for l in old if l.startswith("ht-prod-k8s-")]

# A reader that keeps loading the file during the rotation, as the hook does on every tool
# call: every read must parse and must hold at least one token of the group.
seen, stop = [], threading.Event()
def reader():
    while not stop.is_set():
        try:
            labels = set(load_forms(TSV).values())
            seen.append(any(l.startswith("ht-prod-k8s-") for l in labels))
        except Exception:
            seen.append(False)
t = threading.Thread(target=reader)
t.start()

r = rot("add", TSV, "prod", "k8s", "2")
rows = table()
new_k8s = [l for l, _, _ in rows if l.startswith("ht-prod-k8s-") and l not in old]
check("add: two new labels, numbered after the old ones",
      r.returncode == 0 and new_k8s == ["ht-prod-k8s-z2", "ht-prod-k8s-c3"])
check("add: old rows unchanged, in place", rows[:len(old_rows)] == old_rows)
check("add: values unique, gen_tokens.sh format",
      len(set(values())) == len(values()) and all(len(v) == 25 and v[0].isalpha() for v in values()))
check("add: old and new values both detected",
      all(detects(old[l]) for l in old) and all(detects(v) for l, v, _ in rows if l in new_k8s))
check("add: file mode kept (0640)", os.stat(TSV).st_mode & 0o777 == 0o640)
check("add: output has labels only, no values", not any(v in r.stdout + r.stderr for v in values()))

before = open(TSV, "rb").read()
r = rot("retire", TSV, *old_k8s, "ht-prod-k8s-z2", "ht-prod-k8s-c3")
check("retire: refused when a group would keep no token",
      r.returncode != 0 and "would keep no token" in r.stderr and open(TSV, "rb").read() == before)
r = rot("retire", TSV, "ht-prod-k8s-x9")
check("retire: unknown label refused, file unchanged", r.returncode != 0 and open(TSV, "rb").read() == before)
r = rot("retire", TSV, "--group", "ht-prod-ci", "--before", "2000-01-01")
check("retire --before: nothing older, file unchanged", r.returncode != 0 and open(TSV, "rb").read() == before)
r = rot("retire", TSV, "--group", "ht-prod-ci", "--before", "2999-01-01")
check("retire --before: refused when no newer token exists",
      r.returncode != 0 and "would keep no token" in r.stderr and open(TSV, "rb").read() == before)

r = rot("retire", TSV, *old_k8s)
stop.set()
t.join()
labels = [x[0] for x in table()]
check("retire: old labels gone, new ones and the other group kept",
      r.returncode == 0 and labels == [l for l in old if l not in old_k8s] + new_k8s)
check("retire: retired values no longer detected, new ones still are",
      not any(detects(old[l]) for l in old_k8s) and all(detects(v) for l, v, _ in table() if l in new_k8s))
check("retire: file mode kept (0640)", os.stat(TSV).st_mode & 0o777 == 0o640)
check("retire: output has labels only, no values", not any(v in r.stdout + r.stderr for v in old.values()))
# Date-based retirement: the old ci rows are back-dated (test setup), the new one is dated today.
rot("add", TSV, "prod", "ci", "1")
lines = [l.rsplit("\t", 1)[0] + "\t2026-01-01\n" if l.split("\t")[0] in old else l for l in open(TSV)]
with open(TSV, "w") as f:
    f.writelines(lines)
r = rot("retire", TSV, "--group", "ht-prod-ci", "--before", "2026-06-01")
check("retire --before: old rows of the group gone, new one kept",
      r.returncode == 0 and [x[0] for x in table()] == new_k8s + ["ht-prod-ci-z2"])
check(f"concurrent reader: every one of {len(seen)} loads parsed and held a token of the group",
      len(seen) > 0 and all(seen))
check("no temporary files left", sorted(os.listdir(d)) == ["tokens.tsv", "tokens.tsv.lock"])
sys.exit(1 if fails else 0)
