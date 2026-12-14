"""M42 live test: boot a TEST VM "nettest" on the G16 through Aether's own SSHTransport (the daemon's key, used
only by ssh), never the workshop, and run net_livetest_guest.py in it.

docs/m42.md §9 "Live test". Run from a scratch folder (AETHER_DATA_DIR pointing there too, so settings does not
make data/ in the checkout).

Before the root steps (§12): ``boot`` (M38 golden), ``run MODE PORT`` against a test proxy on vsock PORT, with
test-ca.crt (the test proxy's public CA certificate, copied from the G16) in the scratch folder.

After the root steps (§12, live test 3): ``boot --net`` (golden-net: the CA in the system store, the forwarder
unit), ``net MODE`` (py.run with the agent's proxy variables and the online profile; MODE net), ``kill AFTER``
(a slow download, ``net-off`` AFTER seconds in, the next request, then ``net-on`` and one more request),
``netstatus``, ``netlog [TAIL]``, ``netoff``, ``neton``.

usage: net_livetest_vm.py boot [--net] | run MODE PORT | net MODE | kill AFTER | stop | status
                          | netstatus | netlog [TAIL] | netoff | neton"""
import base64, json, os, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from aether.config import settings                       # noqa: E402
from aether.vm.remote import SSHTransport, RemoteVirtualMachine   # noqa: E402

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("AETHER_LIVETEST_DIR", ".")).resolve()
STATE = WORK / "vm_state.json"
NAME = "nettest"
assert NAME != "workshop"
transport = SSHTransport("aethervm@192.168.0.249", settings.VM_KEY, settings.VM_KNOWN_HOSTS)
vm = RemoteVirtualMachine(transport, NAME, directory=WORK / "vm-nettest", call_timeout=150,
                          net="--net" in sys.argv[2:])


def attach():
    vm.cid = json.loads(STATE.read_text())["cid"]
    vm._booted = True
    vm._alive_cache = (time.monotonic(), True)


def guest_source(mode: str, port: int = 0, ca: str = "") -> str:
    return (HERE / "net_livetest_guest.py").read_text().replace("__MODE__", mode).replace("__PORT__", str(port)) \
        .replace("__CA__", ca)


def run_guest(src: str, **params) -> dict:
    vm.call("fs.write", path="probe.py", data=base64.b64encode(src.encode()).decode())
    t0 = time.monotonic()
    res = vm.call("py.run", path="probe.py", **params)
    res["wall_s"] = round(time.monotonic() - t0, 1)
    return res


cmd = sys.argv[1]
if cmd == "boot":
    t0 = time.monotonic()
    vm.renew()
    vm.start()
    ping = vm.wait_agent(180)
    STATE.write_text(json.dumps({"cid": vm.cid, "net": vm.net}))
    print(json.dumps({"cid": vm.cid, "net": vm.net, "up_s": round(time.monotonic() - t0, 1), "ping": ping}))
elif cmd == "run":
    mode, port = sys.argv[2], int(sys.argv[3])
    attach()
    print(json.dumps(run_guest(guest_source(mode, port, (WORK / "test-ca.crt").read_text()), timeout=20)))
elif cmd == "net":   # golden-net's own path: the agent's proxy variables, the system store, the online profile
    attach()
    ca_sha256 = ((vm.net_status().get("status") or {}).get("ca_sha256") or "")
    print(json.dumps(run_guest(guest_source(sys.argv[2], ca=ca_sha256), proxy=True, profile="online", timeout=110)))
elif cmd == "kill":   # net-off AFTER seconds into a slow 10 MB download, then the next request, then net-on
    after = float(sys.argv[2])
    attach()
    src = guest_source("netkill")
    result, marks = {}, {}

    def guest():
        result.update(run_guest(src, proxy=True, profile="online", timeout=60))

    worker = threading.Thread(target=guest)
    worker.start()
    time.sleep(after)
    marks["net-off sent (epoch)"] = round(time.time(), 2)
    marks["net-off reply"] = transport.run("net-off")
    marks["net-off answered (epoch)"] = round(time.time(), 2)
    worker.join()
    print(json.dumps({"marks": marks, "guest": result}))
elif cmd == "stop":
    vm._booted = True
    vm.stop()
    print(json.dumps(transport.run("status", NAME)))
elif cmd == "status":
    print(json.dumps(transport.run("status", NAME)))
elif cmd == "netstatus":
    print(json.dumps(vm.net_status()))
elif cmd == "netlog":
    print(json.dumps(vm.net_log(int(sys.argv[2]) if len(sys.argv) > 2 else 100)))
elif cmd == "netoff":
    print(json.dumps(vm.net_off()))
elif cmd == "neton":   # the user's verb (not in remote.VERBS): through vm_net.py's own sender
    sys.path.insert(0, str(HERE))
    from vm_net import net_on   # noqa: E402
    print(json.dumps(net_on(transport)))
else:
    sys.exit(__doc__)
