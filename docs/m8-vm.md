# M8 VM — the controlled world as a real virtual machine

M8 shipped with the sandboxed habitat as its closed world. The roadmap asked for
a VM. This adds one: a Debian 13 arm64 desktop under Apple's built-in
Virtualization.framework, which Aether perceives as pixels and drives with a
pointer and keyboard.

## Result

`PYTHONPATH=src .venv/bin/python -m aether.examples.m8_vm`, with Qwen3.5-9B on llama-server:

- The VM boots in 5 s, and the Eye sees `Mousepad / notes.txt` through OCR.
- Mission: "write a shopping list with milk, eggs and bread, one per line, then save the file."
- The task completed in 27 s, and the VM was checkpointed as `task-1` beforehand.
- `notes.txt` on the VM's disk reads `milk\neggs\nbread`.

`tests/test_vm.py` replays a scripted Operator in the VM (about 10 s). It is skipped when the VM is not provisioned.

## Setup (one time)

```
PYTHONPATH=src .venv/bin/python -m aether.vm.provision
```

1. The approved Debian `nocloud` image (283 MB, SHA512-checked) is cloned with APFS (`cp -c`) and grown to 6 GB.
2. **Boot 1** runs `passwd -d root` once through `systemd.run` and powers off. No password is ever typed or stored.
3. **Boot 2** has a NAT network. It logs in on the serial console and installs
   `xvfb openbox xterm mousepad xdotool imagemagick python3 dbus-x11 fonts-dejavu-core cloud-guest-utils`,
   106 MB from deb.debian.org. The agreed limit was 500 MB, and the script stops before installing if the download is larger.
4. Boot 2 then adds user `aether`, `/srv/world`, the guest agent and three systemd units.
5. Finally it disables unattended upgrades and locks root again.

`--resume` redoes boot 2 on a half-provisioned disk. `--update-agent` copies a changed agent into the VM with no network, using the same one-boot unlock, and locks root again.

Files are copied over the console as base64 in 512-character lines. A heredoc would not work here: its terminator would share a line with the status echo of `run()`.

## Run time

`Application(body="vm")`, or `AETHER_BODY=vm` for the CLI (`/vm` shows its state):

| Piece | What it does |
|---|---|
| `aether-vm` (Swift, ad-hoc signed with `com.apple.security.virtualization`) | EFI boot; virtio console on stdio; vsock 5000 bridged to `data/vm/vm.sock`; a NAT device **only with `--net`**, used only for provisioning |
| `agent.py` (in the guest, user `aether`) | Captures the screen as PNG via `import`, numbering frames by a hash of a 25% copy. Sends keys, text, moves and clicks via `xdotool`. Launches only `mousepad` and `xterm`. Reads and writes files under `/srv/world` only. |
| `VMComponent` | Boots the VM, then opens `mousepad notes.txt`. Pings the agent every 2 s and restarts the VM at most 3 times an hour. Offers `VM.Checkpoint` (LOW), `VM.Snapshot` (MEDIUM) and `VM.Restore` (HIGH, user approval). |
| `VMDriver` | The HAL driver: Screen, Keyboard and Mouse work on it unchanged |
| `DesktopAnalyzer` | Scene from pixels with no LLM: the window title gives app and document (`notes.txt - Mousepad`), OCR lines give the body, and alarm words give the status |
| Body | Same verified actions as before. `Motor(max_speed=160)` lets the pointer cross 1024 px in a few PID steps. |

## Decisions

- **Guest agent over vsock, not hypervisor input devices.** Virtualization.framework
  has no API to inject keys or read the framebuffer without a window. An agent
  that uses XTest on an Xvfb display is headless and deterministic, and it gives the
  focused window's title for free. It runs as an unprivileged user, and its file
  ops are confined to `/srv/world`.
- **No network after provisioning.** `VMComponent` always boots without a network
  device; this is structural, not a firewall rule. The host reaches the guest only through vsock.
- **Snapshots are APFS clones of the raw disk.** They are instant and
  crash-consistent: unsaved editor buffers are not in them. A restore stops the VM,
  swaps the disk, reboots and reopens the editor. Ticks pause during a restore so
  the watchdog does not race it.
- **Published frames carry no pixels.** `Frame.as_dict` keeps only the image's
  length on the DMZ. The analyzer takes the pixels from the driver's latest capture.
- **Apps keep their settings in memory** (`GSETTINGS_BACKEND=memory`). Otherwise
  a VM stopped mid-edit greets the next boot with Mousepad's "restore session?" dialog.
- **What the VM world does not have yet:** mail (the habitat's Mail tab has no
  counterpart), and the erase guard, which needs the habitat's `save_preview`. In
  the VM, a destructive save is caught only after the fact, by the checkpoint.
- **Tests and the demo boot an APFS clone** (`data/vm-test`, `data/vm-demo`), so
  they never touch the provisioned disk or its snapshots.

## Not verified

- Long missions that need the pointer, such as menus and dialogs. This run used only keys.
- How well the OCR copes with GTK dialogs.
- Recovery when the guest's X server dies.
