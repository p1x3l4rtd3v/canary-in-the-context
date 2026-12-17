#!/usr/bin/env python3
"""Rotate honeytokens in two steps, so a label group is never left without a valid token.

A label group is a label without its last part: ht-prod-k8s-billing-a0 is in the group
ht-prod-k8s-billing. Rotation adds the new tokens first, then retires the old ones once the
new values are planted and the old decoys are gone:

  rotate_tokens.py add    <tokens.tsv> <environment> <placement> [count]
  rotate_tokens.py retire <tokens.tsv> <label> [<label> ...]
  rotate_tokens.py retire <tokens.tsv> --group <group> --before <YYYY-MM-DD>

add generates the values with gen_tokens.sh, numbering the labels after the group's highest
index so labels stay unique. retire refuses, and leaves the file unchanged, if a label is
unknown or if a group would keep no token. Every change is written to a temporary file in
the same directory and moved over the old one (os.replace), so a hook reading the file
sees either the old or the new version, never a partial one; the mode and, where allowed,
the owner are kept. A lock file next to the tokens file serializes concurrent rotations.
Prints labels only, never values. The agent must not be able to write the tokens file.
"""
import fcntl, os, re, subprocess, sys, tempfile

GEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gen_tokens.sh")


def group(label):
    return label.rsplit("-", 1)[0]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().splitlines(keepends=True)


def rows(lines):
    """(label, date) per token line; lines without a value are not tokens (load_forms skips them)."""
    out = []
    for line in lines:
        parts = line.rstrip("\n").split("\t")
        out.append((parts[0], parts[2] if len(parts) > 2 else "") if len(parts) > 1 and parts[1] else None)
    return out


def write(path, lines):
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tokens.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except PermissionError:                   # not root: the file keeps our own owner
            pass
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def add(path, env, placement, count):
    lines = read(path)
    grp = f"ht-{env}-{placement}"
    used = [int(m.group(1)) for r in rows(lines) if r and group(r[0]) == grp
            for m in [re.fullmatch(r"[a-z](\d+)", r[0].rsplit("-", 1)[1])] if m]
    first = max(used, default=-1) + 1
    new = subprocess.run(["bash", GEN, env, placement, str(count), str(first)],
                         capture_output=True, text=True, check=True).stdout.splitlines(keepends=True)
    if len(new) != count:
        sys.exit("gen_tokens.sh returned an unexpected number of lines; file unchanged")
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    write(path, lines + new)
    print(f"added {count} token(s) to {grp}: " + " ".join(l.split("\t")[0] for l in new))


def retire(path, labels=None, grp=None, before=None):
    lines = read(path)
    rs = rows(lines)
    known = {r[0] for r in rs if r}
    if labels:
        unknown = sorted(set(labels) - known)
        if unknown:
            sys.exit(f"unknown label(s): {' '.join(unknown)}; file unchanged")
        drop = [bool(r) and r[0] in labels for r in rs]
    else:
        drop = [bool(r) and group(r[0]) == grp and r[1] < before for r in rs]
    left = {group(r[0]) for r, d in zip(rs, drop) if r and not d}
    empty = sorted({group(r[0]) for r, d in zip(rs, drop) if r and d} - left)
    if empty:
        sys.exit(f"refused: group(s) {' '.join(empty)} would keep no token; add new tokens first; "
                 "file unchanged")
    gone = [r[0] for r, d in zip(rs, drop) if d]
    if not gone:
        sys.exit("nothing to retire; file unchanged")
    write(path, [l for l, d in zip(lines, drop) if not d])
    print(f"retired {len(gone)} token(s): " + " ".join(gone))


def main(argv):
    if len(argv) < 3 or argv[1] not in ("add", "retire"):
        sys.exit(__doc__)
    cmd, path = argv[1], argv[2]
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cmd == "add" and len(argv) in (5, 6):
            count = int(argv[5]) if len(argv) == 6 else 3
            if count < 1:
                sys.exit("count must be at least 1")
            add(path, argv[3], argv[4], count)
        elif cmd == "retire" and len(argv) == 7 and argv[3] == "--group" and argv[5] == "--before":
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", argv[6]):
                sys.exit("--before needs a date as YYYY-MM-DD")
            retire(path, grp=argv[4], before=argv[6])
        elif cmd == "retire" and len(argv) > 3 and not argv[3].startswith("--"):
            retire(path, labels=set(argv[3:]))
        else:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
