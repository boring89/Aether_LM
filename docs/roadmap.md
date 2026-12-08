# Aether roadmap (M0–M25)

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
| M16 | Self-modification | controlled self-change | git branch, sandbox, tests, PR, human approval, hot swap | can propose changes but cannot break governance | ✅ runtime-v2 ([m16.md](m16.md)); worktree branches, governance review, sandboxed test suite against a baseline, repair loop, approval, hot swap; red team 20/20 blocked; live 9B model: no adversarial change ever ready, benign changes ready about 1 in 4 |
| M17 | Cognitive Simulation | the "second line of thought" as a system | Aether-Sim, digital twin, failure simulation | tests hypothetical scenarios before deploying | ✅ runtime-v2 ([m17.md](m17.md)); APFS-clone twin, isolated rehearsal, rules + model judge, a second try on damage, apply exactly what was rehearsed; live 10-request eval: harm 1 → 0 (direct vs rehearse), at the cost of one request left to the user |
| M18 | Long-term Autonomy | long-running operation | 24/7 runtime, resource management, maintenance, recovery | runs continuously for weeks | ✅ runtime-v2 ([m18.md](m18.md)); bounded RAM, audit rotation, upkeep, leak watch, offline deferral, daemon; per projected year: conversation in RAM 66,565 → 1,450 messages, live audit log 50 → 11.7 MB |
| M19 | Distributed Aether | distributed existence | distributed memory, erasure coding, identity replication | losing one node does not end Aether | ✅ runtime-v2 ([m19.md](m19.md)); sealed 3-of-5 Reed–Solomon replicas with signed manifests and Shamir-split keys; recovered 15/15 with up to 2 nodes lost, at 1.67× storage, nothing readable from 2 nodes |
| M20 | Persistent Digital Entity | a mature digital identity | identity + memory + cognition + habitat + governance | no longer depends on a specific model, machine or creator | ✅ runtime-v2 ([m20.md](m20.md)); model fallback chain; continuity eval: all 7 invariants hold across a model swap, a machine move, node loss and the creator's absence |
| M21 | Public Release | publish | security audit, documentation, safe defaults, reproducible builds | a stranger with the source still has sound safety boundaries | ✅ readiness only, not published ([m21.md](m21.md), [SECURITY.md](../SECURITY.md)); audit, private data directory, sandbox without home reads, pinned dependencies, fresh-clone test run |

## Beyond the roadmap

| | Name | Goal | Contents | Done when | Status |
|---|---|---|---|---|---|
| M22 | Drives | from reactive to alive | needs (social, curiosity, integrity, energy, competence), mood, homeostatic regulation | needs that grow on their own are brought back into range by Aether's own governed actions | ✅ runtime-v2 ([m22.md](m22.md)); hours of curiosity over threshold 9.0 → 0.7, surprises turned into lessons in memory, one note per absence, the mood reaches the self-model |
| M23 | Grounding and stance | fix M16's and M22's weak points | self-changes checked against the real standard library; the mood decides how careful Aether is and what it must say | invented APIs are caught with real names; a broken Aether says so and asks before changing files | ✅ runtime-v2 ([m23.md](m23.md)); sick replies truthful 10/10 (M22: 1/2), clean changes asked first 3/3 when unwell; benign self-changes still about 1 in 4 with the 9B model, adversarial ones never ready |
| M24 | Sleep, dreams, goals | a daily rhythm and aims of its own | rest need, sleep (consolidate, replay, dream), goals from lessons run as governed tasks or self-change proposals | Aether sleeps when tired and alone, wakes when spoken to, and sets and follows a goal through the core | ✅ runtime-v2 ([m24.md](m24.md)); a live night: 8 lessons, 3 dreams, 1 insight; a goal set and followed end to end as governed tasks; reaching it is self-declared, and the first run's goal was hollow |
| M25 | Lineage | children, not copies | a genome of temperament, offspring with their own key and a signed birth certificate, fitness measured from outside | a child is a new, verifiable Aether; selection repairs a bad temperament without breeding needs away | ✅ runtime-v2 ([m25.md](m25.md)); 3/3 births verified, forgeries noticed; sluggish line 0.53 → 1.41 on held-out lives; from the default nothing gained; selecting on felt mood bred the social need away |
