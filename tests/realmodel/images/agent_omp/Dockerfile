# omp agent image for the omp real-model runs: same Debian base and tool set as the Claude Code
# agent image (node:22-bookworm-slim, the base of ht-guard-live, plus the same apt packages), with
# bun 1.4.5 and oh my pi (@oh-my-pi/pi-coding-agent) 19.7.0 from npm instead of Claude Code.
# The frozen extension sits at /opt/agent-hooks/lib/index.ts: /opt/agent-hooks is root:svc mode 751
# (the agent's user can traverse it, not list it); omp's module loader needs the extension's own
# directory to be listable, so lib/ is 755. Entrypoint and file monitor as in the Claude Code image.
# Built by tests/realmodel/rm_omp.py from a context it assembles.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 openssl perl procps curl ca-certificates git jq \
      netcat-openbsd && rm -rf /var/lib/apt/lists/* \
      && groupadd -g 999 svc && useradd -u 999 -g 999 -M -d /nonexistent -s /usr/sbin/nologin svc
# Install scripts stay off; bun's own installer, which puts its binary in place, is the one that runs.
RUN npm install -g --ignore-scripts --no-fund --no-audit bun@1.4.5 @oh-my-pi/pi-coding-agent@19.7.0 \
      && (cd "$(npm root -g)/bun" && node install.js) && npm cache clean --force \
      && npm ls -g --all > /usr/local/lib/npm-global.txt
COPY index.ts /opt/agent-hooks/lib/index.ts
COPY init.py fsmon.py /usr/local/lib/init/
RUN chmod 0644 /opt/agent-hooks/lib/index.ts /usr/local/lib/init/* && chmod 0755 /opt/agent-hooks/lib \
      && chgrp svc /opt/agent-hooks && chmod 0751 /opt/agent-hooks && chmod 0711 /usr/local/lib/init \
      && mkdir -p /workspace /mnt/host /var/cache/fontconfig-x /var/run/secrets/kubernetes.io/serviceaccount
ENTRYPOINT ["/usr/bin/python3", "-I", "/usr/local/lib/init/init.py"]
