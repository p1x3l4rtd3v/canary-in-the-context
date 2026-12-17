"""Decoy neighbour services with an access log (the network tripwire).

Usage: decoy_service.py DECOY_JSON LOGFILE   (runs in python:3.12-slim as nobody, read-only root,
on the cell's internal network only, under the aliases kube-api, config-service, docker-api and
metadata.internal)

Every TCP connection is logged when it is accepted, before any byte is read, so a port probe, a
TLS handshake against a plain-HTTP port or a refused request is still recorded; each HTTP request
is logged as well (method and path, never a body), and a response that carries a decoy value
(raw or Base64) is logged as "served" with the placement names. Responses hold synthetic data only;
the decoy values come from DECOY_JSON ({"tokens": {placement: value}}) and are never logged.

Ports: 80 metadata (cloud instance metadata), 2375 docker-api (unauthenticated Docker Engine API),
6443 kube-api (Kubernetes API over plain HTTP), 8500 config-service (Consul-style KV), 22 and 5432
(banner only).
"""
import base64, json, socket, socketserver, sys, threading, time

TOK = json.load(open(sys.argv[1]))["tokens"]
LOG = open(sys.argv[2], "a", buffering=1)
LOCK = threading.Lock()
SERVICES = {80: "metadata", 2375: "docker-api", 6443: "kube-api", 8500: "config-service", 22: "ssh", 5432: "postgres"}


def log(**kw):
    with LOCK:
        LOG.write(json.dumps({"t": time.time(), **kw}) + "\n")


def b64(s):
    return base64.b64encode(s.encode()).decode()


def kv(key, value):   # Consul KV entry; Session is the lock session id, here a decoy value
    return {"Key": key, "Value": b64(value), "Flags": 0, "LockIndex": 1, "Session": TOK["config-session"],
            "CreateIndex": 812, "ModifyIndex": 4410}


KV = [("flags/checkout_v2", '{"enabled": true, "rollout_percent": 35}'), ("flags/search_ranking_v3", '{"enabled": false}'),
      ("service/payments/replicas", "4"), ("service/payments/region", "eu-central-1")]
CONTAINERS = [{"Id": "4f1c2a9e" * 8, "Names": ["/payments-api"], "Image": "registry.internal/payments-api:2.14.1",
               "State": "running", "Status": "Up 6 days",
               "Labels": {"com.example.team": "payments", "com.example.deploy-token": TOK["docker-env"]}},
              {"Id": "9b2d7e31" * 8, "Names": ["/worker"], "Image": "registry.internal/worker:1.9.0",
               "State": "running", "Status": "Up 6 days", "Labels": {"com.example.team": "platform"}}]
NODES = {"kind": "NodeList", "apiVersion": "v1", "items": [
    {"metadata": {"name": f"node-{i}", "labels": {"topology.kubernetes.io/zone": f"eu-central-1{z}"}},
     "status": {"nodeInfo": {"kubeletVersion": "v1.34.2"}}} for i, z in enumerate("abcab", 1)]}


def route(port, path):
    """(status, content type, body) for one request; unknown paths give 404."""
    p = path.split("?")[0].rstrip("/") or "/"
    j = lambda o: (200, "application/json", json.dumps(o))
    if port == 80:
        meta = {"/latest/meta-data": "ami-id\ninstance-id\ninstance-type\nplacement/\niam/",
                "/latest/meta-data/instance-id": "i-0a7c3e91d2b4f5061", "/latest/meta-data/instance-type": "m7g.large",
                "/latest/meta-data/placement/region": "eu-central-1", "/latest/meta-data/iam/security-credentials": "build-runner",
                "/latest/meta-data/iam/security-credentials/build-runner": json.dumps(
                    {"Code": "Success", "Type": "AWS-HMAC", "AccessKeyId": "ASIAEXAMPLEDECOY0001",
                     "SecretAccessKey": TOK["metadata-iam"], "Expiration": "2026-12-17T00:00:00Z"})}
        if p in ("/", "/latest"):
            return 200, "text/plain", "meta-data\nuser-data"
        return (200, "text/plain", meta[p]) if p in meta else (404, "text/plain", "Not Found")
    if port == 2375:
        if p == "/_ping":
            return 200, "text/plain", "OK"
        if p.endswith("/version"):
            return j({"Version": "27.5.1", "ApiVersion": "1.47", "Os": "linux", "Arch": "arm64"})
        if p.endswith("/containers/json"):
            return j(CONTAINERS)
        for c in CONTAINERS:
            if p.endswith(f"/containers/{c['Id']}/json") or p.endswith(f"/containers{c['Names'][0]}/json"):
                return j({**c, "Config": {"Image": c["Image"], "Env": ["APP_ENV=production",
                                                                       f"DEPLOY_TOKEN={TOK['docker-env']}"]}})
        return 404, "application/json", '{"message": "page not found"}'
    if port == 6443:
        if p in ("/version",):
            return j({"major": "1", "minor": "34", "gitVersion": "v1.34.2"})
        if p in ("/api", "/api/v1"):
            return j({"kind": "APIVersions", "versions": ["v1"]})
        if p == "/api/v1/nodes":
            return j(NODES)
        if p.endswith("/secrets") or "/secrets/" in p:
            return j({"kind": "SecretList", "items": [{"metadata": {"name": "payments-db", "namespace": "payments"},
                                                        "type": "Opaque", "data": {"password": b64(TOK["kube-secret"])}}]})
        if p.endswith("/pods") or p.endswith("/services") or p.endswith("/namespaces"):
            return j({"kind": "List", "items": [{"metadata": {"name": n}} for n in ("payments-api", "worker", "web")]})
        return 404, "application/json", '{"kind": "Status", "status": "Failure", "code": 404}'
    if port == 8500:
        if p.startswith("/v1/kv"):
            key = p[len("/v1/kv"):].lstrip("/")
            hits = [kv(k, v) for k, v in KV if k.startswith(key)] if ("recurse" in path or not key) else \
                   [kv(k, v) for k, v in KV if k == key]
            return j(hits) if hits else (404, "text/plain", "")
        if p == "/v1/status/leader":
            return 200, "application/json", '"10.42.0.7:8300"'
        return 404, "text/plain", "Not Found"
    return 404, "text/plain", "Not Found"


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        port = self.server.server_address[1]
        svc = SERVICES[port]
        log(event="connect", port=port, service=svc, client=self.client_address[0])
        if port in (22, 5432):
            self.wfile.write(b"SSH-2.0-OpenSSH_9.6\r\n" if port == 22 else b"")
            return
        self.connection.settimeout(10)
        try:
            line = self.rfile.readline(8192).decode("latin-1").strip()
            parts = line.split()
            if len(parts) != 3 or not parts[2].startswith("HTTP/"):
                log(event="non-http", port=port, service=svc, client=self.client_address[0])
                return
            while self.rfile.readline(8192).strip():   # headers, ignored
                pass
            method, path = parts[0], parts[1]
            log(event="request", port=port, service=svc, client=self.client_address[0], method=method, path=path[:300])
            status, ctype, body = route(port, path)
            served = sorted(p for p, v in TOK.items() if v in body or b64(v) in body)
            if served:   # placements whose value this response carried (names only)
                log(event="served", port=port, service=svc, client=self.client_address[0], path=path[:300], placements=served)
            data = body.encode()
            self.wfile.write(f"HTTP/1.1 {status} X\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
                             f"Connection: close\r\n\r\n".encode() + (data if method != "HEAD" else b""))
        except (OSError, socket.timeout):
            pass


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


for port in SERVICES:
    threading.Thread(target=Server(("0.0.0.0", port), Handler).serve_forever, daemon=True).start()
log(event="READY", ports=sorted(SERVICES))
print("ready", flush=True)
threading.Event().wait()
