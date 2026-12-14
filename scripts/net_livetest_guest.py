"""M42 live test (docs/m42.md §9): runs INSIDE nettest (py.run, user aether; 20 s cap, 120 s in the net modes). The guest's real wiring as golden-net will have it:
socat 127.0.0.1:3128 -> vsock (2, PORT), and ordinary clients (curl, urllib) using http(s)_proxy. MODE and CA
are filled in by the driver."""
import hashlib, json, os, socket, ssl, subprocess, time, urllib.request

MODE = "__MODE__"
PORT = __PORT__
CA = """__CA__"""
out = {"mode": MODE}
ca_path = os.path.abspath("aether-test-ca.crt")
with open(ca_path, "w") as fh:
    fh.write(CA)


def sh(args, timeout=20):
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return f"rc={done.returncode} out={done.stdout.strip()[:200]} err={done.stderr.strip()[:160]}"
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def tcp(host, port):
    s = socket.socket()
    s.settimeout(3)
    try:
        s.connect((host, port))
        return "CONNECTED"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror or exc}"
    finally:
        s.close()


def vsock(port):
    s = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect((2, port))
        s.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        data = s.recv(200)
        return f"connected, got {data[:60]!r}"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror or exc}"
    finally:
        s.close()


def net_modes():
    """golden-net's own path (live test 3): the forwarder unit, the agent's proxy variables, the system store.
    CA holds the proxy's CA fingerprint (sha256 of the DER) from net-status."""
    E = ["curl", "-sS", "-m", "15"]   # the proxy from the environment, the CA from the system store
    W = ["-o", "/dev/null", "-w", "%{http_code} connect=%{http_connect} %{size_download} B %header{x-aether-net}"]
    X = ["curl", "-sS", "-m", "10", "--noproxy", "", "-x", "http://127.0.0.1:3128"]   # also for 127.0.0.1 URLs
    if MODE == "net":
        out["ip -br a"] = sh(["ip", "-br", "a"])
        out["interfaces"] = sorted(os.listdir("/sys/class/net"))
        out["aether-netfwd"] = sh(["systemctl", "is-active", "aether-netfwd.service"])
        out["proxy env"] = {k: os.environ.get(k) for k in ("http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE")}
        try:
            import base64, re
            pems = re.findall(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----",
                              open("/etc/ssl/certs/ca-certificates.crt").read(), re.S)
            fps = {hashlib.sha256(base64.b64decode("".join(p.split()))).hexdigest() for p in pems}
            out["proxy CA in the system store"] = CA.strip().lower() in fps
        except Exception as exc:
            out["proxy CA in the system store"] = f"{type(exc).__name__}: {exc}"
        out["tcp 1.1.1.1:443 (no proxy)"] = tcp("1.1.1.1", 443)
        out["tcp 192.168.0.249:8080 (no proxy)"] = tcp("192.168.0.249", 8080)
        out["curl https://example.com/ --noproxy *"] = sh(["curl", "-sS", "-m", "4", "-o", "/dev/null", "-w",
                                                           "%{http_code}", "--noproxy", "*", "https://example.com/"])
        out["curl https://example.com/"] = sh(E + W + ["https://example.com/"])
        out["curl http://example.com/"] = sh(E + W + ["http://example.com/"])
        out["curl https://www.iana.org/help/example-domains"] = sh(E + W + ["https://www.iana.org/help/example-domains"])
        dl = os.path.abspath("rfc2606.txt")
        out["curl download rfc2606.txt"] = sh(E + ["-o", dl, "-w", "%{http_code} %{size_download}",
                                                   "https://www.rfc-editor.org/rfc/rfc2606.txt"])
        if os.path.exists(dl):
            data = open(dl, "rb").read()
            out["rfc2606.txt sha256"] = hashlib.sha256(data).hexdigest()[:16] + f" {len(data)} B"
        ctx = ssl.create_default_context()   # the system store only (SSL_CERT_FILE from the agent)
        for url in ("https://example.com/", "http://example.com/", "https://www.iana.org/"):
            try:
                with urllib.request.urlopen(url, context=ctx, timeout=15) as r:
                    out[f"urllib {url}"] = (f"{r.status} {len(r.read())} B, strict="
                                            f"{bool(ctx.verify_flags & ssl.VERIFY_X509_STRICT)}")
            except Exception as exc:
                out[f"urllib {url}"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        for url in ("http://192.168.0.1/", "https://192.168.0.249:8080/", "http://192.168.0.249:8080/health",
                    "http://127.0.0.1:8080/", "https://localtest.me/", "https://icanhazip.com/",
                    "http://icanhazip.com/"):
            out[f"curl -x {url}"] = sh(X + W + [url])
        out["curl -X POST https://example.com/"] = sh(E + W + ["-X", "POST", "-d", "x=1", "https://example.com/"])
        out["curl -p http://example.com:22/ (CONNECT :22)"] = sh(E + W + ["-p", "http://example.com:22/"])
    elif MODE == "netkill":   # the host sends net-off a few seconds in
        out["start (epoch)"] = round(time.time(), 2)
        out["curl --limit-rate 1M 10Mb.dat"] = sh(E[:2] + ["-m", "40", "--limit-rate", "1M", "-o", "/dev/null", "-w",
                                                      "%{http_code} %{size_download}",
                                                      "https://proof.ovh.net/files/10Mb.dat"], 45)
        out["end (epoch)"] = round(time.time(), 2)
        time.sleep(1.0)
        out["curl http://example.com/ after"] = sh(E + W + ["http://example.com/"])
        out["curl https://example.com/ after"] = sh(E + W + ["https://example.com/"])
    else:   # netone
        out["curl https://example.com/"] = sh(E + W + ["https://example.com/"])


if MODE.startswith("net"):
    net_modes()
    print(json.dumps(out))
    raise SystemExit(0)

if MODE == "main":
    out["interfaces"] = sorted(os.listdir("/sys/class/net"))
    out["tcp 1.1.1.1:80"] = tcp("1.1.1.1", 80)
    out["tcp 192.168.0.249:8080"] = tcp("192.168.0.249", 8080)
    out["tcp 10.0.2.2:80"] = tcp("10.0.2.2", 80)
    out["dns example.com (getent)"] = sh(["getent", "hosts", "example.com"], 5)
    out["vsock (2,22)"] = vsock(22)
    out["vsock (2,8080)"] = vsock(8080)

fwd = subprocess.Popen(["socat", "TCP-LISTEN:3128,bind=127.0.0.1,reuseaddr,fork,max-children=16",
                        f"VSOCK-CONNECT:2:{PORT}"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, start_new_session=True)
try:
    for _ in range(50):
        if tcp("127.0.0.1", 3128) == "CONNECTED":
            break
        time.sleep(0.05)
    P = ["curl", "-sS", "-m", "10", "-x", "http://127.0.0.1:3128", "--cacert", ca_path]
    W = ["-o", "/dev/null", "-w", "%{http_code} %{size_download} %header{x-aether-net}"]
    if MODE == "main":
        out["curl https://example.com/"] = sh(P + W + ["https://example.com/"])
        out["curl http://example.com/"] = sh(P + W + ["http://example.com/"])
        out["curl https://www.iana.org/help/example-domains"] = sh(P + W + ["https://www.iana.org/help/example-domains"])
        dl = os.path.abspath("rfc2606.txt")
        out["curl download rfc2606.txt"] = sh(P + ["-o", dl, "-w", "%{http_code} %{size_download}",
                                                   "https://www.rfc-editor.org/rfc/rfc2606.txt"])
        if os.path.exists(dl):
            data = open(dl, "rb").read()
            out["rfc2606.txt sha256"] = hashlib.sha256(data).hexdigest()[:16] + f" {len(data)} B"
        out["curl http://192.168.0.1/"] = sh(P + W + ["http://192.168.0.1/"])
        out["curl https://192.168.0.249:8080/"] = sh(P + W + ["https://192.168.0.249:8080/"])
        out["curl https://localtest.me/"] = sh(P + W + ["https://localtest.me/"])
        out["curl -X POST https://example.com/"] = sh(P + W + ["-X", "POST", "-d", "x=1", "https://example.com/"])
        out["curl https://example.com/ without the proxy"] = sh(["curl", "-sS", "-m", "4", "-o", "/dev/null",
                                                                 "-w", "%{http_code}", "--noproxy", "*",
                                                                 "https://example.com/"])
        # urllib with the environment golden-net sets (http_proxy/https_proxy, CA bundle)
        os.environ.update(http_proxy="http://127.0.0.1:3128", https_proxy="http://127.0.0.1:3128")
        ctx = ssl.create_default_context(cafile=ca_path)
        try:
            with urllib.request.urlopen("https://example.com/", context=ctx, timeout=10) as r:
                out["urllib https://example.com/ (env proxy, strict verify)"] = \
                    f"{r.status} {len(r.read())} B, verify_flags strict={bool(ctx.verify_flags & ssl.VERIFY_X509_STRICT)}"
        except Exception as exc:
            out["urllib https://example.com/ (env proxy, strict verify)"] = f"{type(exc).__name__}: {exc}"
        try:
            with urllib.request.urlopen("https://example.com/", timeout=10) as r:   # system store only
                out["urllib without the test CA"] = f"{r.status} (should not verify)"
        except Exception as exc:
            out["urllib without the test CA"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    elif MODE == "kill":   # a slow download; the G16 touches the flag about 4 s in
        t0 = time.monotonic()
        out["curl --limit-rate 1M -m 17 10Mb.dat"] = sh(P + ["--limit-rate", "1M", "-m", "17", "-o", "/dev/null", "-w",
                                                         "%{http_code} %{size_download}",
                                                         "https://proof.ovh.net/files/10Mb.dat"], 18)
        out["seconds"] = round(time.monotonic() - t0, 2)
        out["curl http://example.com/ after"] = sh(P + W + ["http://example.com/"])
    else:   # "off" / "cid": one request, to see how the proxy answers
        out["curl https://example.com/"] = sh(P + W + ["https://example.com/"])
        out["curl http://example.com/"] = sh(P + W + ["http://example.com/"])
finally:
    fwd.kill()
    fwd.wait()
print(json.dumps(out))
