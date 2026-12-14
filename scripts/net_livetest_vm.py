"""M42 live test, part 2: boot a TEST VM "nettest" on the G16 through Aether's own SSHTransport (the daemon's key,
used only by ssh), never the workshop; run guest_probe.py in it against a test proxy (as ych, vsock 13128).

docs/m42.md §9 "Live test". Run from a scratch folder (AETHER_DATA_DIR pointing there too, so settings does not
make data/ in the checkout); that folder holds test-ca.crt (the test proxy's public CA certificate, copied from
the G16) and vm_state.json (nettest's CID). The guest program is scripts/net_livetest_guest.py.

usage: net_livetest_vm.py boot | run MODE PORT | stop | status      (MODE: main, kill, off, cid)"""
import base64, json, os, sys, time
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
vm = RemoteVirtualMachine(transport, NAME, directory=WORK / "vm-nettest", call_timeout=40)

cmd = sys.argv[1]
if cmd == "boot":
    t0 = time.monotonic()
    vm.renew()
    vm.start()
    ping = vm.wait_agent(180)
    STATE.write_text(json.dumps({"cid": vm.cid}))
    print(json.dumps({"cid": vm.cid, "up_s": round(time.monotonic() - t0, 1), "ping": ping}))
elif cmd == "run":
    mode, port = sys.argv[2], int(sys.argv[3])
    vm.cid = json.loads(STATE.read_text())["cid"]
    vm._booted = True
    vm._alive_cache = (time.monotonic(), True)
    src = (HERE / "net_livetest_guest.py").read_text().replace("__MODE__", mode).replace("__PORT__", str(port)) \
        .replace("__CA__", (WORK / "test-ca.crt").read_text())
    vm.call("fs.write", path="probe.py", data=base64.b64encode(src.encode()).decode())
    t0 = time.monotonic()
    res = vm.call("py.run", path="probe.py", timeout=20)
    res["wall_s"] = round(time.monotonic() - t0, 1)
    print(json.dumps(res))
elif cmd == "stop":
    vm._booted = True
    vm.stop()
    print(json.dumps(transport.run("status", NAME)))
elif cmd == "status":
    print(json.dumps(transport.run("status", NAME)))
