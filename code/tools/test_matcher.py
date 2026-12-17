"""Differential test: the indexed matcher in all three copies against the plain loop.

The plain loop, [label for variant, label in forms.items() if variant in s], is the reference.
Every copy of matcher() must return exactly the same list for every input: the Claude Code
hook (index forced on for every string, and with its default size threshold), the LiteLLM
guardrail (skipped if litellm is not importable) and the pi extension (skipped without Node
22.6 or later, run with --experimental-strip-types). The pi loadForms output is also compared
with the Python load_forms. Seeded, so a failure reproduces. Prints PASS, FAIL or SKIP per part.

Run: python3 code/tools/test_matcher.py [cases]   (default 3000 random cases)
"""
import base64, json, os, random, shutil, subprocess, sys, tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "code", "claude-code"))
import honeytoken_posttooluse as hook   # noqa: E402

rnd = random.Random(20261216)
N = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
K = hook.K
NOISE = "abcdef0123456789ABCDEF+/=_-xyz .,:\n\tGHIJ" + "éü漢字ß€"   # non-ASCII around hits


def reference(forms, s):
    return [label for variant, label in forms.items() if variant in s]


def token():
    kind = rnd.random()
    if kind < 0.3:                                # gen_tokens.sh style: letter + 24 hex
        return rnd.choice("amzcqhktwe") + "".join(rnd.choice("0123456789abcdef") for _ in range(24))
    if kind < 0.5:                                # short: every form below 2*K, loop only
        return "".join(rnd.choice("abcXYZ019") for _ in range(rnd.randint(1, 7)))
    if kind < 0.6:                                # non-ASCII value
        return "".join(rnd.choice("aé漢1Z") for _ in range(rnd.randint(4, 20)))
    return "".join(rnd.choice("0123456789abcdefABCDEFghij") for _ in range(rnd.randint(1, 40)))


def token_set():
    toks = [token() for _ in range(rnd.randint(1, 10))]
    base = rnd.choice(toks)
    toks.append(base + token()[:rnd.randint(1, 6)])          # a token that extends another
    toks.append(base[len(base) // 2:] + token())             # overlaps the end of another
    if rnd.random() < 0.3:
        toks.append(base[:rnd.randint(1, len(base))])        # a prefix of another
    pool = [f"lbl-{i}" for i in range(len(toks))] + ["shared"]
    return [(rnd.choice(pool), t) for t in toks]


def forms_of(pairs, d):
    path = os.path.join(d, "t.tsv")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(f"{label}\t{value}\t2026-12-16\n" for label, value in pairs)
    return hook.load_forms(path)


def text_for(forms):
    n = rnd.choice([0, 5, 40, 300, 3000])
    s = [rnd.choice(NOISE) for _ in range(n)]
    variants = list(forms)
    for _ in range(rnd.choice([0, 0, 1, 2, 4])):             # hits at every alignment, start, end
        v = rnd.choice(variants)
        where = rnd.choice(["start", "end", "grid", "any"])
        pos = {"start": 0, "end": len(s),
               "grid": min(len(s), (K + 1) * rnd.randint(0, len(s) // (K + 1)) + rnd.randint(0, 2 * K + 1)),
               "any": rnd.randint(0, len(s))}[where]
        if rnd.random() < 0.15 and len(v) > 2:               # a split form: must stay a miss
            v = v[: len(v) // 2] + "\n" + v[len(v) // 2:]
        s[pos:pos] = list(v)
    return "".join(s)


def cases(d):
    out = []
    for _ in range(N):
        forms = forms_of(token_set(), d)
        out.append((forms, text_for(forms)))
    # Explicit: a token whose forms are all shorter than 2*K, inside a large string, at the end.
    short = forms_of([("short-only", "q7Z")], d)
    assert all(len(v) < 2 * K for v in short)
    big = "".join(rnd.choice(NOISE) for _ in range(100_000))
    out += [(short, big + "q7Z"), (short, "q7Z" + big), (short, big[:50_000] + "cTda" + big)]
    # Large strings above the hook's thresholds, with hits at the end and at offsets 0..2K+1.
    forms = forms_of(token_set() + token_set() + token_set() + token_set(), d)
    assert len(forms) >= hook.MANY
    for off in range(2 * K + 2):
        v = rnd.choice(list(forms))
        out.append((forms, big[: 9 * 4000 + off] + v + big[: 40_000]))
    out.append((forms, big + rnd.choice(list(forms))))
    out.append((forms, big))                                  # benign
    return out


def sequence(d):
    """One forms set, many strings through one matcher: the hook switches to the index once
    the scanned total passes LARGE, so later small strings use the index too."""
    forms = forms_of(token_set() + token_set() + token_set() + token_set(), d)
    return forms, [text_for(forms) for _ in range(300)]


def report(name, bad, total, skip=None):
    if skip:
        print(f"SKIP  {name}: {skip}")
        return 0
    print(f"{'FAIL' if bad else 'PASS'}  {name}: {total - bad} of {total} cases identical to the loop")
    return 1 if bad else 0


def main():
    d = tempfile.mkdtemp()
    fails = 0
    try:
        all_cases = cases(d)
        refs = [reference(f, s) for f, s in all_cases]
        print(f"      {len(all_cases)} cases, {sum(bool(r) for r in refs)} with hits")

        limits = hook.LARGE, hook.MANY
        hook.LARGE = hook.MANY = 0                            # index for every string
        bad = sum(hook.matcher(f)(s) != r for (f, s), r in zip(all_cases, refs))
        hook.LARGE, hook.MANY = limits
        fails += report("hook matcher, index forced", bad, len(all_cases))
        bad = sum(hook.matcher(f)(s) != r for (f, s), r in zip(all_cases, refs))
        fails += report(f"hook matcher, default thresholds {limits}", bad, len(all_cases))
        forms, texts = sequence(d)
        find = hook.matcher(forms)
        bad = sum(find(s) != reference(forms, s) for s in texts)
        fails += report(f"hook matcher, one matcher over {len(texts)} strings "
                        f"({sum(map(len, texts)):,} characters)", bad, len(texts))

        try:
            sys.path.insert(0, os.path.join(REPO, "code", "litellm"))
            import honeytoken_guardrail as gw
        except ImportError as e:
            fails += report("LiteLLM matcher", 0, 0, skip=f"cannot import ({e.name})")
        else:
            bad = sum(gw.matcher(f)(s) != r for (f, s), r in zip(all_cases, refs))
            fails += report("LiteLLM matcher", bad, len(all_cases))
            sample = os.path.join(d, "sample.tsv")
            with open(sample, "w", encoding="utf-8") as f:
                f.writelines(f"{l}\t{v}\t2026-12-16\n" for l, v in token_set() + token_set())
            same = list(gw.load_forms(sample).items()) == list(hook.load_forms(sample).items())
            fails += report("LiteLLM load_forms == hook load_forms", 0 if same else 1, 1)

        fails += ts_part(d, all_cases, refs)
        same = ts_block("code/omp/honeytoken.ts") == ts_block("code/pi/honeytoken.ts")
        fails += report("omp loadForms and matcher == pi copy", 0 if same else 1, 1)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(1 if fails else 0)


def ts_block(rel):
    """The loadForms and matcher functions of a TypeScript extension, as source text."""
    src = open(os.path.join(REPO, *rel.split("/")), encoding="utf-8").read()
    start = src.index("function loadForms(")
    return src[start:src.index("\n}\n", src.index("function matcher(")) + 3]


def ts_part(d, all_cases, refs):
    node = shutil.which("node")
    if not node:
        return report("pi matcher (TypeScript)", 0, 0, skip="node not found")
    major, minor = (int(x) for x in subprocess.run([node, "-p", "process.versions.node"],
                    capture_output=True, text=True).stdout.split(".")[:2])
    if (major, minor) < (22, 6):
        return report("pi matcher (TypeScript)", 0, 0, skip="needs Node 22.6+ for --experimental-strip-types")
    src = open(os.path.join(REPO, "code", "pi", "honeytoken.ts"), encoding="utf-8").read()
    with open(os.path.join(d, "ext.ts"), "w", encoding="utf-8") as f:
        f.write(src + "\nexport { loadForms, matcher };\n")       # test access only
    sample = os.path.join(d, "sample.tsv")
    with open(sample, "w", encoding="utf-8") as f:
        f.writelines(f"{l}\t{v}\t2026-12-16\n" for l, v in token_set() + token_set() + token_set())
    with open(os.path.join(d, "cases.json"), "w", encoding="utf-8") as f:
        json.dump({"sample": sample, "cases": [[list(fm.items()), s] for fm, s in all_cases]}, f)
    with open(os.path.join(d, "driver.mjs"), "w") as f:
        f.write("""import { readFileSync } from "node:fs";
const { loadForms, matcher } = await import(new URL("./ext.ts", import.meta.url));
const { sample, cases } = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = cases.map(([pairs, s]) => matcher(new Map(pairs))(s));
console.log(JSON.stringify({ forms: [...loadForms(sample)], out }));
""")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", os.path.join(d, "driver.mjs"),
                        os.path.join(d, "cases.json")], capture_output=True, text=True, cwd=d)
    if r.returncode:
        print(r.stderr[-2000:])
        return report("pi matcher (TypeScript)", 1, 1)
    res = json.loads(r.stdout)
    bad = sum(o != ref for o, ref in zip(res["out"], refs)) + abs(len(res["out"]) - len(refs))
    fails = report("pi matcher (TypeScript)", bad, len(refs))
    same = [tuple(p) for p in res["forms"]] == list(hook.load_forms(sample).items())
    return fails + report("pi loadForms == hook load_forms", 0 if same else 1, 1)


if __name__ == "__main__":
    main()
