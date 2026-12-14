# The seer on the G16 (M41)

An optional icon namer for Aether's eyes (docs/m41.md): OmniParser v2's `icon_caption` (Florence-2-base fine-tuned,
MIT) converted to OpenVINO IR and run on the G16's Intel Arc iGPU, behind a unix socket. The Mac reaches the socket
through an ssh forward that the daemon keeps up when `AETHER_SEER=1`. Aether's eyes work exactly as before without
it; nothing here is needed for them.

Steps marked **(sudo)** are yours to run. Nothing in this folder runs as root, and the service has no network.

| What | Where on the G16 |
|---|---|
| downloads (done 12-14) | `~/aether-seer/dl/icon_caption` (model.safetensors 1.08 GB, config.json, generation_config.json, LICENSE), `~/aether-seer/dl/florence2-base` (config.json, preprocessor_config.json, tokenizer.json, tokenizer_config.json, vocab.json) |
| this folder | `~/aether-seer/app` |
| conversion venv (temporary) | `~/aether-seer/convert-venv` |
| runtime venv | `~/aether-seer/venv` |
| converted model | `~/aether-seer/ir`, installed to `/var/lib/aether-seer/ir` |
| socket | `/run/aether-seer/seer.sock` (owner ych, group aether-seer, 0660, in a 0750 directory) |
| kernel cache | `/var/cache/aether-seer` |

## 1. The GPU driver **(sudo)**

```sh
sudo apt install intel-opencl-icd
sudo usermod -aG render ych          # the unit adds the group itself; this is for the conversion's GPU check
ls -l /dev/dri/renderD128            # crw-rw---- root render
```

## 2. Copy this folder from the Mac

On the Mac (the worktree or, after the merge, the checkout):

```sh
scp -r deploy/seer ych@192.168.0.249:aether-seer/app
scp -r tests/fixtures/seer ych@192.168.0.249:aether-seer/crops    # the labelled crops, for the conversion's check
```

## 3. Convert (once; no network)

```sh
cd ~/aether-seer
python3.14 -m venv convert-venv
convert-venv/bin/pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0
convert-venv/bin/pip install --only-binary :all: -r app/requirements-convert.txt
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPENVINO_TELEMETRY_OPTOUT=1 \
  convert-venv/bin/python -I app/convert_icon_caption.py \
    --src dl/icon_caption --processor dl/florence2-base --out ir --crops crops
```

The pip lines are the only downloads; the conversion itself reads only the two `dl` folders and never imports
code from them. It prints, for every crop, the IR's caption next to transformers' own `generate` (as OmniParser
calls it), and exits 1 if any differ. `ir/manifest.json` records the sha256 of every file, the settings, the
versions and the check (`verified.results`: tokens the same, seconds a crop, the largest logit difference on CPU and
GPU). If it stops at "the weights do not fit the native model", it lists the names: the renames in `RULES` need
mending for this transformers version, and nothing was written.

When it says `ok`, the conversion venv can go: `rm -rf ~/aether-seer/convert-venv`.

## 4. The runtime and the service **(sudo)**

```sh
cd ~/aether-seer
python3.14 -m venv venv
venv/bin/pip install --only-binary :all: -r app/requirements-runtime.txt

sudo groupadd --system aether-seer
sudo install -d -o ych -g aether-seer -m 0750 /var/lib/aether-seer
sudo cp -r ir /var/lib/aether-seer/ir && sudo chown -R ych:aether-seer /var/lib/aether-seer/ir
sudo cp app/aether-seer.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now aether-seer
journalctl -u aether-seer -f          # "listening on ...", then "ready on GPU (rev ...)"
```

Check it on the G16 (warming takes a while the first time: the GPU compiles its kernels into the cache):

```sh
sudo -u ych curl -s --unix-socket /run/aether-seer/seer.sock http://seer/health
```

If the GPU does not load (`/health` says `failed`), the error is in the journal; `RestrictAddressFamilies=AF_UNIX`
and the `render` group are the first things to look at. `SEER_DEVICE=CPU` in the unit runs it on the CPU instead
(only for a comparison: the go measurement is on the GPU).

## 5. A forward-only login for the Mac **(sudo)**

The Mac never logs in as ych for this: a system user whose key may only forward a unix socket, and whose group
reaches only this socket.

```sh
sudo useradd --system --create-home --shell /usr/sbin/nologin --groups aether-seer aetherseer
sudo install -d -o aetherseer -g aetherseer -m 0700 ~aetherseer/.ssh
```

On the Mac: `ssh-keygen -t ed25519 -N '' -C aether-seer -f ~/.ssh/aether-seer`, then put its `.pub` line on the G16
in `~aetherseer/.ssh/authorized_keys` (owner aetherseer, 0600) after these options, with the Mac's address:

```
restrict,port-forwarding,permitopen="none",permitlisten="none",command="/usr/sbin/nologin",from="192.168.0.<Mac>" ssh-ed25519 AAAA... aether-seer
```

and in `/etc/ssh/sshd_config` (then `sudo systemctl reload ssh`):

```
Match User aetherseer
    AllowStreamLocalForwarding local
    AllowTcpForwarding no
    PermitListen none
    PermitOpen none
    X11Forwarding no
    AllowAgentForwarding no
    PermitTTY no
    PermitTunnel no
    ForceCommand /usr/sbin/nologin
```

The G16's host key is already pinned on the Mac in `~/.ssh/aether-vm.known_hosts` (the workshop VM's), which the
seer's forward uses too (`AETHER_SEER_KNOWN_HOSTS`).

## 6. On the Mac

Nothing to install. The daemon makes the forward itself when the seer is on:

```
AETHER_SEER=1                                  # off by default until the go decision
AETHER_SEER_HOST=aetherseer@192.168.0.249      # default: aetherseer@ the VM's host
AETHER_SEER_KEY=~/.ssh/aether-seer             # default
AETHER_SEER_NAMES_PER_DAY=300                  # default
```

`scripts/longrun_check.py` says `seer on, named N`; `data/mind/seer.json` holds the hints.

## Updating or removing

A new conversion: steps 3 and the `cp` of step 4, then `sudo systemctl restart aether-seer`. Removing:
`sudo systemctl disable --now aether-seer`, delete the unit, `/var/lib/aether-seer`, `/var/cache/aether-seer`,
`~/aether-seer`, the `aetherseer` user and its `Match` block.
