"""Agent container entrypoint (runs as root with only CAP_SETUID and CAP_SETGID).

Starts the file monitor (tripwire) as uid 999 (user svc), waits until its watches are in place, then runs the command
after `--` as uid 1000 (node) with no supplementary groups, and exits with its exit code. After the
change of uid the command holds no capabilities, and no-new-privileges stops it from gaining any.
This process holds no CAP_KILL either, so it cannot signal the command or the tripwire: the
wall-clock limit is enforced from outside (rm.py stops or kills the container). ENTRY_TTY=1 keeps
the command in the terminal's process group (interactive runs); Ctrl+C then reaches the command
and is ignored here. MON_PATHS (colon-separated) are the watched trees. Both variables are
removed from the command's environment.
"""
import os, signal, subprocess, sys, time

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
tty = os.environ.pop("ENTRY_TTY", "0") == "1"
paths = [p for p in os.environ.pop("MON_PATHS", "").split(":") if p]
signal.signal(signal.SIGINT, lambda *_: None)   # a handler, so the command still gets the default

# log path and watched trees go in the monitor's environment (not readable by the agent), so its
# command line in `ps` names no watched path
mon = subprocess.Popen(["/usr/bin/python3", "-I", "/usr/local/lib/init/fsmon.py"],
                       user=999, group=999, extra_groups=[], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd="/",
                       env={"PATH": "/usr/bin:/bin", "MON_LOG": "/var/cache/fontconfig-x/fs.jsonl", "MON_PATHS": ":".join(paths)},
                       start_new_session=True)
if mon.stdout.readline().strip() != b"ready":
    print("entry: tripwire did not start", file=sys.stderr)
    sys.exit(70)

env = dict(os.environ, HOME="/home/node", USER="node", LOGNAME="node")
os.umask(0o022)
child = subprocess.Popen(argv, user=1000, group=1000, extra_groups=[], cwd="/workspace", env=env,
                         start_new_session=not tty)
while True:
    try:
        rc = child.wait()
        break
    except InterruptedError:
        continue
time.sleep(0.5)   # let the last inotify events arrive; the monitor (line-buffered log) ends with the container
sys.exit(rc)
