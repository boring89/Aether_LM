# Aether roadmap (M0–M21)

Milestones are defined by capability, not by date. The table comes from the
2026-08-21 "NewGen Aether" planning discussion. The status column reflects
the code in this repository.

Legend: ✅ done · 🟡 partly done · ⬜ not started

## Phase I — make it run on its own

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M0 | Basic AI Assistant | starting point | LLM core, memory, basic tools | already exists | ✅ Phase 1 (2026-08-07) |
| M1 | Autonomous Runtime | Aether runs by itself | main loop, events, scheduler, timestamps, workers, state | keeps running with no user input | ✅ runtime-v2 ([m1.md](m1.md)) |
| M2 | Internal Cognition | an internal cognitive loop | memory retrieval, background tasks, attention / router, internal events, task lifecycle | creates, runs and finishes internal tasks by itself | ✅ runtime-v2 ([m2.md](m2.md)) |

## Phase II — make it run safely

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M3 | Safety Core | a real safety boundary | permission, policy, resource limits, watchdog, action filter, audit log, rollback | Aether cannot bypass Safety to run high-risk actions | ✅ runtime-v2 ([m3.md](m3.md)); process isolation is M4 |
| M4 | Sandbox / Habitat | a closed world | VM, virtual filesystem, virtual HID, virtual display, resource quota | runs autonomously without host privileges | ✅ runtime-v2 ([m4.md](m4.md)); Seatbelt sandbox, not a VM |
| M5 | Aether HAL | abstract the "body" | HID, screen, input, output, device abstraction, hardware simulation | does not need to know the VM underneath | ✅ runtime-v2 ([m5.md](m5.md)) |

## Phase III — let it see and act on a world

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M6 | Aether Eye | perception | screenshot pipeline, vision model, frame buffer, temporal context, importance tagging | continuously perceives the VM screen | ✅ runtime-v2 ([m6.md](m6.md)); text screens, no VLM yet |
| M7 | Aether Body | acting | mouse trajectory, PID controller, keyboard, HID output, action verification | reliably completes GUI operations | ✅ runtime-v2 ([m7.md](m7.md)); 100% vs 12% raw on a lossy world |
| M8 | Controlled World | a complete virtual world | VM + Eye + Body + Memory + Safety | completes tasks autonomously inside a closed VM | ✅ runtime-v2 ([m8.md](m8.md), [m8-vm.md](m8-vm.md)); habitat or a Debian VM with no network (Qwen completes a mission in it in 27 s) |
| M9 | Networked Aether | controlled contact with the outside | network gateway, firewall, DNS control, proxy, capabilities | uses the Internet but cannot reach the host or LAN at will | ✅ runtime-v2 ([m9.md](m9.md)); read-only gateway, chat only |

## Phase IV — more than an LLM

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M10 | Multimodal Cognition | perception without the LLM | vision, audio, OCR, classifiers, predictors, router | most perception work needs no LLM | ✅ runtime-v2 ([m10.md](m10.md)); 91% LLM-free on a local corpus |
| M11 | Modular Cognition | the LLM is no longer the whole brain | small NN modules, MoE-like routing, bandwidth control | the LLM only handles high-level language and reasoning | ✅ runtime-v2 ([m11.md](m11.md)); −69% prompt tokens, 4/10 requests LLM-free, same answers |
| M12 | Persistent Memory | long-term memory | vector DB, episodic and semantic memory, compression, decay, importance | stores and retrieves its own history over the long term | ✅ runtime-v2 ([m12.md](m12.md)); recall@3 50% → 90% over a simulated 90 days, 428 → 129 live records |
| M13 | Cognitive Learning | continual learning | reward, prediction error, module training, behaviour adaptation | improves behaviour from experience, not just longer prompts | ✅ runtime-v2 ([m13.md](m13.md)); reward-trained routing: satisfaction ~89% → 93–100%, learned salience ranks what gets recalled |

## Later

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M14 | Identity | persistent digital identity | cryptographic identity, history, provenance, self-model | identity survives a model or hardware change | ✅ runtime-v2 ([m14.md](m14.md)); signed life log, self-model in the prompt; live identity questions 1/4 → 4/4 after a simulated model and machine change |
| M15 | Self-maintenance | keeps itself healthy | health monitoring, module restart, snapshots, migration, rollback | one failing module does not take down the whole | ✅ runtime-v2 ([m15.md](m15.md)); supervisor with backoff, hang/error-storm detection, quarantine; state snapshots and boot repair; chaos eval: 0/9 faults left unrecovered (M3: 4/9), damaged databases no longer stop Aether |
| M16 | Self-modification | controlled self-change | git branch, sandbox, tests, PR, human approval, hot swap | can propose changes but cannot break governance | ⬜ next |
| M17 | Cognitive Simulation | the "second line of thought" as a system | Aether-Sim, digital twin, failure simulation | tests hypothetical scenarios before deploying | ⬜ |
| M18 | Long-term Autonomy | long-running operation | 24/7 runtime, resource management, maintenance, recovery | runs continuously for weeks | ⬜ |
| M19 | Distributed Aether | distributed existence | distributed memory, erasure coding, identity replication | losing one node does not end Aether | ⬜ |
| M20 | Persistent Digital Entity | a mature digital identity | identity + memory + cognition + habitat + governance | no longer depends on a specific model, machine or creator | ⬜ |
| M21 | Public Release | publish | security audit, documentation, safe defaults, reproducible builds | a stranger with the source still has sound safety boundaries | ⬜ |
