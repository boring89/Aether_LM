"""M42 live test, part 2 (docs/m42.md §9): runs INSIDE nettest (py.run, user aether, 20 s cap). The guest's real wiring as golden-net will have it:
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


def sh(args, timeout=12):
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
