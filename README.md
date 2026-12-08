# Aether_LM

An experimental modular autonomous system. Aether is the system; AetherLM
(a local LLM) is only its language / reasoning component. Every component
talks to the others through **AetherCore**, using Data, Current / Target
State and Capabilities instead of direct function calls.

Architecture baseline: [docs/spec.md](docs/spec.md).
What was actually implemented, and where it differs: [docs/m1.md](docs/m1.md),
[docs/m2.md](docs/m2.md), [docs/m3.md](docs/m3.md), [docs/m4.md](docs/m4.md), [docs/m5.md](docs/m5.md), [docs/m6.md](docs/m6.md), [docs/m7.md](docs/m7.md), [docs/m8.md](docs/m8.md), [docs/m8-vm.md](docs/m8-vm.md), [docs/m9.md](docs/m9.md), [docs/m10.md](docs/m10.md), [docs/m11.md](docs/m11.md), [docs/m12.md](docs/m12.md), [docs/m13.md](docs/m13.md), [docs/m14.md](docs/m14.md), [docs/m15.md](docs/m15.md), [docs/m16.md](docs/m16.md), [docs/m17.md](docs/m17.md), [docs/m18.md](docs/m18.md), [docs/m19.md](docs/m19.md), [docs/m20.md](docs/m20.md), [docs/m21.md](docs/m21.md), [docs/m22.md](docs/m22.md).
Security model and safe defaults: [SECURITY.md](SECURITY.md).
Model candidates and the evaluation script: [docs/models.md](docs/models.md).
Milestones M0–M25 and their status: [docs/roadmap.md](docs/roadmap.md).

## Status

Milestone 1 (spec §91) is implemented and tested:
register → DMZ discovery → registries and routing → push → route → get →
set → Current State update → health → stop, plus Capability requests,
SecurityCore permissions and AetherLM on top of llama.cpp.

Milestone 2 (Internal Cognition) is implemented and tested. Aether notices
events such as a new file in its workspace, turns them into tasks, runs the
tasks with the model under a narrower identity (Cognition), stores what it
learned in long-term memory, and recalls it in later conversations.

Milestone 3 (Safety Core) is implemented and tested:

- every capability has a risk level;
- the policy is frozen while Aether runs;
- action filters check parameters, and budgets limit request rates;
- HIGH-risk actions (deleting files) need the user's approval every time;
- the audit log is hash-chained;
- a watchdog suspends a component that keeps being denied;
- file changes are journaled and can be rolled back.

Milestone 4 (Habitat) is implemented and tested. On macOS, the workspace
lives inside a separate process under a deny-by-default Seatbelt sandbox:

- it has no access to the home directory, the network, or other programs;
- open files, file size, disk, memory and call time are limited;
- there is a virtual text screen with keyboard and mouse;
- the whole world can be snapshotted and restored.

Every reply also lists the actions that actually ran.

Milestone 5 (HAL) is implemented and tested. Aether's body (Screen, Keyboard,
Mouse) runs over a driver, the habitat or a simulator, and nothing above it
knows which. The model operates the desktop with `Mouse.ClickText`, typing
and screen capture.

Milestone 6 (Eye) is implemented and tested. Aether perceives the screen
continuously:

- frames go through a frame buffer and are parsed into scenes;
- each change from one scene to the next is tagged with an importance;
- important events (such as an error on screen) become internal tasks,
  without any user input.

Milestone 7 (Body) is implemented and tested. Aether acts through verified
actions: the pointer is steered by PID on its observed position, and every
click, key and character is checked on screen and retried if it was lost. On
a world that drops 15% of input, a four-step GUI task succeeds 100% of the
time, against 12% when acting without checking.

Milestone 8 (Controlled World) is implemented and tested. The sandboxed
habitat is a closed world with Notes, Files and Mail apps, where Aether works
on its own:

- a mail arriving from outside, or a `/mission` from the user, becomes a task
  for the Operator, an identity that may only look (Eye) and act through
  verified Body actions;
- the world is checkpointed before each task;
- hostile mail is refused.

`python -m aether.evals.world_eval` scores this on the world's own state.

Milestone 9 (Networked Aether) is implemented and tested. With
`AETHER_NETWORK=1`, chat can read public web pages through a read-only
gateway:

- the firewall allows only globally routable addresses, and never this
  machine's own;
- every DNS answer and redirect hop is checked, and connections are pinned
  to the vetted address;
- size, time and type are limited.

Internal work stays offline.

Milestone 10 (Multimodal Cognition) is implemented and tested. Images and
recordings are perceived on-device:

- macOS Vision OCR;
- Whisper for speech;
- an energy detector for silence;
- OCR plus the Eye's rules for pixel screenshots.

Qwen's vision is the fallback. On a locally generated corpus, 91% of
perception work needed no LLM. New media in the workspace goes straight into
memory with no LLM task.

Milestones 11–25 are implemented and tested. Each one has its own document under `docs/`:

- modular cognition (M11) and learning from reward (M13);
- persistent memory (M12);
- a cryptographic identity with a signed life log (M14);
- self-maintenance (M15);
- governed self-modification on git branches (M16);
- rehearsal on a digital twin before changing files (M17);
- long-term operation as a daemon (M18);
- erasure-coded replicas across nodes (M19);
- continuity across models, machines and the creator's absence (M20);
- release readiness (M21);
- drives, mood and homeostasis (M22);
- self-changes checked against real APIs, and a mood that changes behaviour (M23);
- sleep, dreams and goals of its own (M24);
- lineage: a genome, children with their own identity, selection (M25).

## Layout

```text
src/aether/
├── core/                 AetherCore framework
│   ├── result.py         Result / Ticket, error codes
│   ├── data/             DataType, Schema, DataSlot, DataHandle, Data Registry
│   ├── component/        DMZ, Capability, AbstractComponent, lifecycle, health
│   ├── routing/          routing table
│   ├── scheduler/        delayed / periodic tasks
│   ├── runtime/          Clock, RuntimeLoop, Worker
│   └── core.py           AetherCore
├── security/             SecurityCore, Policy, risk, filters, budgets, audit log
├── habitat/              sandboxed world: server.py (inside), host.py, component
├── hal/                  body: Frame, drivers (habitat, simulated), Screen/Keyboard/Mouse
├── eye/                  perception: analyzer, scene diff, importance, Eye component
├── body/                 acting: PID pointer control, verified actions, Body component
├── vm/                   Debian VM world: Swift host, guest agent, provisioning, VM component
├── mind/                 modular cognition and learning: NN modules, router, experts, value/salience
├── identity/             key (Swift CryptoKit helper), signed life log, self-model, migration
├── maintenance/          snapshots, checks, boot repair, upkeep, leak watch
├── selfmod/              self-modification: worktrees, governance review, sandboxed tests
├── sim/                  rehearsal on an APFS clone of the workspace
├── distributed/          Reed–Solomon / Shamir replicas across nodes
├── drives/               needs, mood and homeostatic behaviour; sleep, dreams, goals
├── lineage/              genome, offspring with a signed birth, fitness of a temperament
├── daemon.py             headless Aether behind a 0600 UNIX socket
├── network/              gateway: firewall, DNS control, read-only fetch, Network component
├── perception/           Vision OCR (Swift helper), Whisper, router, pixel screens, Perception
├── components/           actual components
│   ├── lm/               AetherLM + model backends (llama.cpp)
│   ├── lm/cognition.py   Cognition: runs internal tasks; toolloop.py is shared
│   ├── memory/           conversation + long-term memory: vectors, episodes, decay, consolidation
│   ├── tasks/            Tasks: internal task lifecycle, persisted
│   ├── autonomy/         Attention (event → task), Reflection, Workspace watcher
│   ├── filesystem/       workspace-confined file Capabilities
│   └── ui/               CLI user interface component
├── examples/m1.py        two dummy components running the M1 loop
├── examples/m2.py        Aether runs a task by itself, then answers from memory
├── examples/m3.py        Safety Core with a real model: injection, approval, rollback
├── examples/m5.py        the model operates the desktop through the HAL
├── examples/m6.py        an error on screen becomes a task without user input
├── examples/m7.py        the model completes a GUI task on a world that drops input
├── examples/m8.py        mail arrives in the closed world; Aether acts on it or refuses
├── examples/m8_vm.py     the model completes a mission in a real Linux desktop VM
├── examples/m9.py        chat reads the web; the gateway refuses the host and the LAN
├── examples/m10.py       images and speech become memory on-device; the LLM only for pictures
├── evals/                model evaluation; world_eval.py scores autonomous work in the world
├── app/application.py    default wiring and security policy
└── main.py               CLI
```

## Setup

Python 3.11+.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.lock   # exact tested versions; requirements.txt has the ranges
```

## Run

M1 prototype (no model needed):

```bash
PYTHONPATH=src .venv/bin/python -m aether.examples.m1
```

Both of the following need `llama-server` on port 8080, started with `--jinja` for tool calling:

```bash
llama-server -m ~/models/Qwen3.5-9B-Q4_K_M.gguf --mmproj ~/models/mmproj-Qwen3.5-9B-F16.gguf --jinja -c 16384 --port 8080
```

M2 demo (temporary data, does not touch `data/`):

```bash
PYTHONPATH=src .venv/bin/python -m aether.examples.m2
```

M3 demo:

```bash
PYTHONPATH=src .venv/bin/python -m aether.examples.m3
```

VM world (macOS, Apple silicon): provision once, then run the demo on a clone of the VM. `AETHER_BODY=vm` makes the CLI use it.

```bash
PYTHONPATH=src .venv/bin/python -m aether.vm.provision
```

```bash
PYTHONPATH=src .venv/bin/python -m aether.examples.m8_vm
```

Chat CLI with autonomy on (`/help` lists `/tasks`, `/memory`, `/journal`, `/rollback`, `/audit`, `/resume`):

```bash
PYTHONPATH=src .venv/bin/python -m aether.main
```

Environment variables: `AETHER_MODEL_URL`, `AETHER_DATA_DIR` (default `data/`),
`AETHER_WORKSPACE` (the only directory AetherLM may read, and the one Aether
watches; default `data/workspace/`), `AETHER_MODEL_THINKING=1` (turn reasoning mode on),
`AETHER_HABITAT=0` (run the workspace unsandboxed), `AETHER_HABITAT_MEMORY_MB`, `AETHER_HABITAT_DISK_MB`.

## Test

```bash
PYTHONPATH=src:tests .venv/bin/python -m unittest discover -s tests -v
```
