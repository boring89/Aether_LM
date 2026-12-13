# Moving Aether's VM to the G16: plan (12-13)

The user asked whether the VM can move to the G16 step by step, with a higher spec. A read-only survey
(three readers and a critic, 12-13) says yes. Nothing has been installed, downloaded or changed on the G16.

## What the VM is today

- In the long run the VM is only the headless **workshop**: 768 MB, 2 vCPUs, booted on demand from a fresh APFS
  clone, shut down after 10 idle minutes (`application.py:431-437`). The desktop body (pixels, pointer) is off.
- Every caller goes through three capabilities: `VM.Run` (programs, puzzle solvers, the exam), `VM.Story` (text
  adventures) and `VM.Chess`. The agent protocol is newline JSON over vsock; nothing in it is tied to the Mac.
- About 15–30 boots and ~270 calls a day; up 3.5–5.7 h a day, mostly the idle tail. A boot reaches the agent in
  5–8 s.
- The only Mac-bound pieces: the APFS clone (`vm/component.py:106-111`), the Swift host (Virtualization.framework),
  the arm64 guest image, and three `pgrep aether-vm` checks (`daemon.py:283`, `top.py:91`, `scripts/dashboard.py`).

## What the G16 has

- Intel Core Ultra 9 185H (22 threads), 30 GB RAM (~27 GB free), 843 GB free, `/dev/kvm`.
- **No virtualization software.** `ych` is in the `lxd` group, but LXD is not installed.
- `ych` can use `/dev/kvm` only through the desktop login's ACL (gone after a reboot with no login), and cannot open
  `/dev/vhost-vsock` (root:kvm 0660), which the guest agent needs.

## Decisions

- **QEMU/KVM from apt, not LXD or Incus.** LXD listens on vsock for its own agent (a guest could reach the host),
  and with `ych` in the `lxd` group an installed LXD makes `ych` root-equivalent.
- **QEMU runs as a dedicated user `aethervm`, never as `ych`.** `ych` owns the llama-server binary and the model
  key and may restart `aether-model` without a password: an escape as `ych` could take over the model server.
- **Transport: one SSH connection per agent connection**, with a dedicated key that may only run a fixed command
  (`command="/srv/aether-vm/aether-vmctl",restrict,from="<Mac>"`), to the `aethervm` user. No new port on the
  LAN (the G16 exposes only 22 and 8080 today), no forwarding.
- **The guest has no network, structurally**: `-nodefaults -nic none -sandbox on,…`; the command builder refuses
  any netdev. Nothing on the G16 may listen on vsock (checked by the end-to-end test and the hourly check).
- **Higher spec:** 4 vCPUs pinned to efficiency cores 12–19, 4 GB, a fresh qcow2 overlay on a read-only golden
  image per boot.
- **Fallback:** if the G16 is unreachable the Mac VM is used, chosen once per boot, never mid-session. Whether the
  Mac may still boot a VM at all (`AETHER_VM_FALLBACK=none`) is the user's choice.
- The image checksum that `docs/m8-vm.md` promises but the code never checks is verified (`vm/images.py`).

## Steps

| # | Step | Needs |
|---|---|---|
| 1 | Write the remote backend, the G16 control script, image verification, the Linux boot-disk path, the `pgrep` replacements, and tests with a fake transport, on a separate branch (`vm-g16`), not in the long run's checkout. | Nothing: no install, no download |
| 2 | Create user `aethervm` (no password, not in sudo/lxd/adm) and `/srv/aether-vm`, owned by root together with `images/`, `aether-vmctl` and later `golden.qcow2` (aether-vmctl refuses to run otherwise, 12-13), with `run/`, `work/` and `snapshots/` (0700) owned by `aethervm`; suggested: remove `ych` from `lxd`. | **The user runs sudo** |
| 3 | `sudo apt install --no-install-recommends qemu-system-x86 qemu-utils ovmf mtools` (25 packages, ~26 MB). | **User approves the download; runs sudo** |
| 4 | ~~A udev rule~~ Not needed: on the G16 both `/dev/kvm` and `/dev/vhost-vsock` are already `root:kvm 0660`, so `aethervm` joins `kvm` (done by `scripts/g16/vm-setup.sh`, with steps 2, 3 and 5). Suggested: DHCP reservations for the G16 (192.168.0.249) and the Mac (192.168.0.120, which the key's `from=` pins). | **The user runs sudo** |
| 5 | A new ed25519 key on the Mac (`~/.ssh/aether-vm`, outside the repo and data/), its public half in `~aethervm/.ssh/authorized_keys` with the restrictions above; the G16 host key pinned. | **The user does it** |
| 6 | Download the Debian 13 nocloud **amd64** image and SHA512SUMS (~300 MB, estimated from the 283 MB arm64 one) to the G16 and verify it. | **User approves the download** |
| 7 | Provision the golden image on the G16 (its one networked boot fetches the guest packages from deb.debian.org, estimated 100–300 MB including frotz and stockfish), and write a manifest (image hash, package list, agent hash, qemu/ovmf versions). The finished image goes in with one root step, `install -o root -g root -m 0644 <image> /srv/aether-vm/images/golden.qcow2` (aether-vmctl refuses a golden image its user could change). | **User approves the download; runs one sudo** |
| 8 | End-to-end check on the G16: no network in the guest, no vsock listener on the host, the agent's limits hold, one Run/Story/Chess, snapshot and restore, no leftover qemu, model speed with the VM running. | Nothing new |
| 9 | Switch the workshop to the G16 (`AETHER_VM_HOST` in the daemon's plist), watch 2–3 days. | **User approves the plist change; after 12-22** |
| 10 | Later, each the user's call: snapshots and restore on the G16 (Restore stays HIGH), the desktop body, `AETHER_VM_FALLBACK=none`, looser per-program limits. | User decides |

## Progress

- **12-13 12:53, steps 2–5 done.** The user ran `scripts/g16/vm-setup.sh` with sudo. QEMU 10.2.1 and OVMF 2025.11 are installed (25 packages, 26.7 MB). `aethervm` exists (uid 997, groups aethervm and kvm only). `/srv/aether-vm` is laid out as planned, and `vhost_vsock` loads at boot. The Mac's key is `~/.ssh/aether-vm`, with the host key pinned in `~/.ssh/aether-vm.known_hosts`.
- **Checked from the Mac with the new key:**
  - `info`, `status` and `snapshots` answer through `aether-vmctl` and pass its install check (`golden: false`, as expected).
  - Refused: any other command (`BAD_COMMAND`, injection included), a pty or shell, port forwarding (`administratively prohibited`), and the user's own key as `aethervm`.
  - No new listener on the G16 (TCP 22, 8080 and the system ones; no vsock), and no qemu running.
  - The package enabled `qemu-kvm.service`, a one-shot that prepares the module, KSM and hugepages; it runs no VM.
- **12-13 12:59, step 6 done (the user's yes).** The dated build `debian-13-nocloud-amd64-20261209-2687.tar.xz` (304 MB, holding one 3 GB `disk.raw`) and its SHA512SUMS are on the G16 in `~ych/aether-vm-download/20261209-2687/`, read-only. Both were fetched over HTTPS with a generic User-Agent. The file matched SHA512SUMS on the G16 and a second copy of SHA512SUMS fetched separately from the Mac. The hash is pinned in `vm/images.py`. Debian publishes no signature for the cloud images' SHA512SUMS (`.sign` and `.asc` return 404), so HTTPS plus two matching copies is the check.
- **12-13 13:40, the G16 provisioning path is written** (`provision --backend qemu`, commits 0d94437 and 8a4a0b0), run by ych in `~/aether-vm-build` with the code and the 8 story files copied there.
  - What it does: verify and unpack the pinned image (sparse: 912 MB real of 3 GB), boot 1 without a network (clear root), boot 2 with QEMU's user-mode NAT (the M8 packages plus `frotz` and `stockfish`, the agent, the units, the story files, each checked by SHA256 in the guest), lock root, power off, then convert to `golden.qcow2` with `golden.json` (image, packages, agent, units, games, qemu and OVMF versions). qemu is pinned to cores 12–19 like aether-vmctl.
  - The agent is only checked to be enabled and valid Python here: ych cannot open `/dev/vhost-vsock`, so its first real answer comes in step 8 under aether-vmctl.
  - `--dry-run` (two boots without a network, a console login, a checked file copy, nothing downloaded) passed twice on the G16: kernel 6.12.121+deb13-amd64 on `/dev/hvc0`, root on `/dev/vda1`, no interface but `lo`, no qemu left afterwards.
  - Review (3 lenses, each finding checked by a second agent): one blocker fixed. The console text keeps its newest 200,000 characters, but positions were counted in the trimmed text, so after ~3,000 commands `run()` could never find its token; copying the 2.9 MB of story files is ~5,700 commands, so boot 2 would have stalled 10 minutes and failed. Positions are now absolute (test: 4,500 commands past a 2,000-character cap). Also fixed: the package list is tagged line by line (a glued prompt could hide the first package), and `golden.json` lists exactly the story files copied. Rejected: the default 500 MB limit (step 7 passes `--max-mb 350` anyway).
- **12-13 13:20–13:35, step 7 done (the user's yes).** `provision --backend qemu --max-mb 350`: apt needed 181 MB, installed; the agent, units and 8 story files went in (each checked in the guest); root locked; `golden.qcow2` 1.8 GB (6 GB virtual), `qemu-img check` clean, its SHA256 `59225d2b…070c` matches `golden.json`; 475 packages (frotz 2.55, stockfish 17, xvfb, openbox, python3 3.13.5), no ssh server, no cloud-init. The model kept answering throughout.
- **12-13 14:37, installed by the user** (`sudo install … /srv/aether-vm/images/`): both files root:root 0644 with the same SHA256s; over the VM key, `aether-vmctl info` now says `golden: true` and passes its install check.
- **12-13 14:40–14:55, step 8 done** (from the Mac, over the VM key, as a VM named `e2e` so `workshop` stays untouched):
  - **Boot:** a fresh overlay on the golden image; the agent answered in 7.1 s. qemu runs as `aethervm`, pinned to cores 12–19, with `-nic none`, `-nodefaults` and the sandbox.
  - **Isolation:** the guest has only `lo`; connecting to 10.0.2.2:8080, the G16's 8080 and 22, and 1.1.1.1:53 all fail with "network unreachable"; no DNS. The host has no vsock listener and no new TCP port.
  - **Agent limits:** 600 MB allocation → MemoryError (384 MB cap); a 10 MB file stops at 4 MB (File too large); forks stop at 56 (EAGAIN, 64-process cap); an endless loop is stopped at 20.1 s.
  - **Programs and games:** a program ran; the 8 story files are listed and Advent starts and answers "look"; Stockfish replies e7e5 and reviews the game.
  - **Model speed** (one 96-token generation each; the daemon was using the model too): 40.1 tok/s without the VM, 43.9 with it idle, 44.1 with 4 guest processes spinning for 15 s, 42.7 after. No measurable slowdown; prompt speed 183–211 tok/s throughout.
  - **Stop:** no qemu left; the fresh overlay and the test snapshot are gone.
  - **Found: a snapshot lost recent writes.** A file written just before the snapshot was missing after the restore (it was still in the guest's page cache); with a sync first it was kept. The Mac's clones behave the same, so the fix went to runtime-v2 (5ca4cbd, also cherry-picked here): the component syncs the guest (`fs.sync`, new in the agent; images made before today run a two-line `os.sync()` program) before `VM.Snapshot` and every checkpoint. Checked live through the component on the G16: the file written before the snapshot survives the restore, the one after does not.
- **Next: step 9 after 12-22, on the user's yes** (`AETHER_VM_HOST` in the daemon's plist, watch 2–3 days). Before that, optionally: rebuild the golden image so its agent has `fs.sync` (the fallback works without it).
- (Was) step 7, on the user's yes: `provision --backend qemu --max-mb 350` (stops before installing if apt needs more), then the user runs `sudo install -o root -g root -m 0644 ~/aether-vm-build/golden.qcow2 ~/aether-vm-build/golden.json /srv/aether-vm/images/`.

## When to switch: after the long run (12-22)

- The run's value is weeks under the same conditions. On the G16, Stockfish gets stronger within the same move time
  and programs get more compute, so play and exam scores would jump mid-run.
- A daemon restart loads everything in the checkout, so the work lives on its own branch until then.
- The Mac saves ~768 MB only while the VM is up (3.5–5.7 h a day): useful, not urgent.

Steps 1–8 do not touch the running Aether and can be done before 12-22, each after the user's yes.
