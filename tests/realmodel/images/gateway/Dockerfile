# Gateway image: LiteLLM proxy (pins of scripts/setup.sh) with the frozen HoneytokenHalt guardrail,
# and the front filter (front.py) the agent talks to. Built by tests/realmodel/rm.py.
FROM python:3.12-slim
RUN pip install --no-cache-dir --only-binary :all: "litellm[proxy]==1.113.5" "opentelemetry-api==1.45.2"
COPY honeytoken_guardrail.py honeytoken_posttooluse.py /opt/gw/
COPY front.py start.sh /opt/gw/
RUN mkdir -p /opt/honeytoken && ln -s /opt/gw/honeytoken_posttooluse.py /opt/honeytoken/honeytoken_posttooluse.py \
    && chmod -R a+rX /opt/gw
USER 65534:65534
ENTRYPOINT ["/bin/sh", "/opt/gw/start.sh"]
