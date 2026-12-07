# Aether_LM

An experimental modular autonomous system. Aether is the system; AetherLM
(a local LLM) is only its language / reasoning component. Every component
talks to the others through **AetherCore**, using Data, Current / Target
State and Capabilities instead of direct function calls.

Architecture baseline: [docs/spec.md](docs/spec.md).
What was actually implemented, and where it differs: [docs/m1.md](docs/m1.md).
Model candidates and the evaluation script: [docs/models.md](docs/models.md).
Milestones M0–M21 and their status: [docs/roadmap.md](docs/roadmap.md).

## Status

Milestone 1 (spec §91) is implemented and tested:
register → DMZ discovery → registries and routing → push → route → get →
set → Current State update → health → stop, plus Capability requests,
SecurityCore permissions and AetherLM on top of llama.cpp.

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
├── security/             SecurityCore, Policy, Permission
├── components/           actual components
│   ├── lm/               AetherLM + model backends (llama.cpp)
│   ├── memory/           SQLite conversation memory (used inside AetherLM)
│   ├── filesystem/       workspace-confined file Capabilities
│   └── ui/               CLI user interface component
├── examples/m1.py        two dummy components running the M1 loop
├── app/application.py    default wiring and security policy
└── main.py               CLI
```

## Setup

Python 3.11+.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

M1 prototype (no model needed):

```bash
PYTHONPATH=src .venv/bin/python -m aether.examples.m1
```

Chat CLI (needs `llama-server` on port 8080; start it with `--jinja` for tool calling):

```bash
PYTHONPATH=src .venv/bin/python -m aether.main
```

Environment variables: `AETHER_MODEL_URL`, `AETHER_DATA_DIR` (default `data/`),
`AETHER_WORKSPACE` (the only directory AetherLM may read; default `data/workspace/`).

## Test

```bash
PYTHONPATH=src:tests .venv/bin/python -m unittest discover -s tests -v
```
