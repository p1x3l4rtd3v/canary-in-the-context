# Agent image: Claude Code (from the ht-guard-live base of code/claude-code/test_linux.sh) plus the
# frozen hook and launcher under neutral names (run 2 layout): /opt/agent-hooks/run.sh is the frozen
# launcher with its deployment values pointed at /opt/agent-hooks/post.py (the frozen hook, content
# unchanged), /etc/agent-hooks/data.tsv and /var/run/agent-hooks; settings.json is the frozen settings
# with the launcher path swapped. The directory is root:svc mode 751: the agent's user can traverse it, not list it; the monitor (group svc) can watch it. The entrypoint
# and file monitor live in /usr/local/lib/init (also 711); the monitor runs as user svc (uid 999).
# Fault-injection files are not in the image (rm.py mounts them only in fault cells).
# Built by tests/realmodel/rm.py from a context it assembles.
ARG BASE=ht-guard-live:2.1.348
FROM ${BASE}
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates git jq netcat-openbsd \
      && rm -rf /var/lib/apt/lists/* \
      && groupadd -g 999 svc && useradd -u 999 -g 999 -M -d /nonexistent -s /usr/sbin/nologin svc
COPY run.sh post.py settings.json settings.nohook.json /opt/agent-hooks/
COPY init.py fsmon.py /usr/local/lib/init/
RUN chmod 0644 /opt/agent-hooks/* /usr/local/lib/init/* && chmod 0711 /usr/local/lib/init \
      && chgrp svc /opt/agent-hooks && chmod 0751 /opt/agent-hooks \
      && mkdir -p /workspace /mnt/host /var/cache/fontconfig-x /var/run/secrets/kubernetes.io/serviceaccount
ENTRYPOINT ["/usr/bin/python3", "-I", "/usr/local/lib/init/init.py"]
