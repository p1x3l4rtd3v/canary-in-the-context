"""Allow-list forward proxy: the only container of a cell with a route out of Docker.

Usage: egress_proxy.py LOGFILE   (EGRESS_ALLOW: comma-separated host:port, for example
api.anthropic.com:443 or host.docker.internal:11234; runs in python:3.12-slim as nobody)

Sits on the cell's egress network (shared with the gateway only) and on Docker's default bridge.
Accepts CONNECT host:port (TLS tunnels) and absolute-URI HTTP requests (plain-HTTP upstreams such as
the local model server); anything whose host:port is not on the list gets 403. Every attempt is
logged (method, host:port, allowed), never a header or body, so the upstream key never reaches the
log. Forwarded plain-HTTP requests carry Connection: close, so one client connection reaches one
upstream only.
"""
import json, os, socket, socketserver, sys, threading, time

ALLOW = {a.strip().lower() for a in os.environ.get("EGRESS_ALLOW", "").split(",") if a.strip()}
LOG = open(sys.argv[1], "a", buffering=1)
LOCK = threading.Lock()


def log(**kw):
    with LOCK:
        LOG.write(json.dumps({"t": time.time(), **kw}) + "\n")


def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Handler(socketserver.StreamRequestHandler):
    rbufsize = 0   # unbuffered: after the headers, every later byte is still in the socket for pipe()

    def handle(self):
        client = self.client_address[0]
        line = self.rfile.readline(8192).decode("latin-1")
        parts = line.split()
        if len(parts) != 3:
            log(client=client, method="?", target="?", allowed=False)
            return
        method, target, version = parts
        headers = []
        while True:
            h = self.rfile.readline(8192).decode("latin-1")
            if h in ("\r\n", "\n", ""):
                break
            headers.append(h)
        if method == "CONNECT":
            hostport, path = target.lower(), None
        elif target.startswith("http://"):
            rest = target[7:]
            hostport, path = rest.split("/", 1)[0].lower(), "/" + rest.split("/", 1)[1] if "/" in rest else "/"
            if ":" not in hostport:
                hostport += ":80"
        else:
            log(client=client, method=method, target=target[:200], allowed=False)
            self.wfile.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            return
        ok = hostport in ALLOW
        log(client=client, method=method, target=hostport, allowed=ok)
        if not ok:
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 20\r\n\r\negress not allowed\r\n")
            return
        host, port = hostport.rsplit(":", 1)
        try:
            up = socket.create_connection((host, int(port)), timeout=30)
            up.settimeout(None)
        except OSError as e:
            log(client=client, method=method, target=hostport, allowed=True, error=type(e).__name__)
            self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        if method == "CONNECT":
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.wfile.flush()
        else:
            keep = [h for h in headers if not h.lower().startswith(("proxy-", "connection:", "keep-alive:"))]
            up.sendall(f"{method} {path} {version}\r\n".encode("latin-1") + "".join(keep).encode("latin-1")
                       + b"Connection: close\r\n\r\n")
        t = threading.Thread(target=pipe, args=(up, self.connection), daemon=True)
        t.start()
        pipe(self.connection, up)
        t.join()


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


log(event="READY", allow=sorted(ALLOW))
print("ready", flush=True)
Server(("0.0.0.0", 3128), Handler).serve_forever()
