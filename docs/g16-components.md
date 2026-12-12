# Components the G16 could host ahead of need (12-13)

The user asked which components Aether does not need yet but could be built and deployed on the G16. Three readers mapped the spec's gaps, the long run's pain points and the M37 hosting pattern; three proposers (growth, reliability, worlds) offered 18 ideas; a skeptic per angle kept 9; a ranker merged them. Nothing here is built: downloads need the user's yes, and Mac-side wiring waits until the long run ends (12-22).

Note: written before the context rose to 32768 (12-13); with the model loaded about 1 GB of VRAM is free, not 1.5. None of the kept items uses VRAM.

G16 COMPONENTS: MERGED AND RANKED SHORTLIST

A. DROPPED (keep=false). Each has a one-line reason.
1. aether-solve / aether-oracle (z3, cipher cracker, sequence fitter, deep Stockfish judge; this merges the growth and reliability versions). The puzzles are small, and drives/puzzles.py already makes them and checks the answers. A hand-written oracle would push the exam toward 100% and hide whether Aether's own reasoning is growing. Fresh-seed generalization tests can be done with puzzles.make on the Mac.
2. Chess coach (Stockfish on the G16). Most of it already exists: play.py._judge_move scores every move with Stockfish in the VM, and _chess_lesson feeds lessons into CHESS_PROMPT. A per-game accuracy number is a few lines on the Mac, after 12-22.
3. Skill-generalization grader on a KVM VM. The useful core is a held-out N-seed check in attempt_puzzle, which uses the existing VM.Run and needs no new machine. The KVM part is large effort with no kept solvers to grade yet. The bigger VM on the G16 stays a separate open question for the user.
4. Experience trainer (PyTorch on the life log). There are no labels yet (481 memories, one exam sitting), and mind/nn.py is enough for now. Exporting the life log off the Mac strains the "self stays on the Mac" rule, and the line between this and fine-tuning would have to be asked.
5. aether-critic (small second model on the Arc iGPU). M31 says "no second model" (docs/m31.md l.6), so only the user can lift that. A 1.5-3B checker is weaker than the 9B model it would judge. It would also slow the desktop and overlaps with the grounding checker.
6. Interactive-fiction arena (Jericho/TextWorld). Jericho's state tracking only works for games it supports, and it would take the puzzle out of play. If the VM errors come back, the cheaper fix is to run dfrotz as a plain keyed process.
7. aether-ears (CLAP plus AudioSet tagger). The tagger duplicates SoundAnalysis. The main pain point (invented contrasts) was just fixed in the prompt (ad8d4c0), and CLAP thresholds are poorly calibrated. If wanted later, CLAP goes into the aether-gaze service as a second model.
8. aether-station (long-running simulations). Computing power is not the bottleneck. A kinetics kind added to lab/world.py plus a "check back later" step in memory covers it. It would also overlap with world3d.

B. MERGES
- "Grounding checker" (growth) and "aether-verify" (reliability) become one item: #6 below.
- Narrowed: sentinel to a heartbeat log only (no /v1/busy, no /v1/planned). aether-keep to an off-machine encrypted backup (no Shamir, no lease). aether-model-cpu to CPU only (no Vulkan, no 32k slot). world3d with no HAL or RL. kiwix with no OpenCC. gaze with no OCR and no image-to-image search.
- Shared embedding stack: bge-m3 (#1) is the text embedder. gaze (#7) is the image embedder and can later host CLAP. Pain point 6 (cross-language recall) belongs to #1, not #7.
- Ports, to avoid the proposals' clashes on 8082: 8082 embeddings, 8083 rerank, 8084 heartbeat, 8085 model-cpu, 8086 kiwix wrapper, 8087 gaze, 8088 world3d. Each port needs its own ufw rule allowing only the Mac.

C. KEPT, RANKED (by value to Aether × whether it can be built now and left idle)

1. Multilingual retrieval organ: bge-m3 embeddings plus bge-reranker-v2-m3 (value 4, ready now)
- What: a second CPU-only llama-server from the existing b12977 build in /srv/aether (-ngl 0, own key, its own systemd units). One serves embeddings and one serves rerank, because one server holds one model and rerank needs the --reranking/pooling flags. Check whether b12977's router mode can serve both from one unit.
- How it plugs in: on the Mac, the vectors go into a new 'm3' space in the existing vectors table (there is already a 'space' column), in shadow. They are never compared with NLEmbedding vectors. Records missing an m3 vector are backfilled later. Rerank looks only at the top ~20. The memories stay on the Mac; the G16 only computes vectors.
- Why not needed yet / trigger: switching changes every recall mid-run. Fill it in shadow now and score the 12-10 cross-language quiz cases offline. After 12-22, a config flag switches recall to m3 if it beats Apple's embeddings.
- G16 resources: CPU 4-8 threads, about 1.5-2.5 GB RAM, about 1.3 GB disk, no VRAM. Keeps working while the user runs CUDA.
- Downloads (user must approve): bge-m3 Q8 GGUF (about 630 MB) and bge-reranker-v2-m3 Q8 GGUF (about 640 MB). No new binaries.
- Effort: medium. A re-index is quick (481 memories).
- Evidence: pain point 6 (cross-language recall 2/5 on 12-10, a known limit of the Apple embeddings), pain point 5 (recall misses, denied puzzles it had solved), pain point 8 (search ranking).

2. aether-model-cpu: G16 CPU stand-in while the user has the GPU (value 3, ready now, no downloads)
- What: aether-model-cpu.service with the same Qwen3.5-9B GGUF, -ngl 0, -c 8192, about 8 threads, Nice=10, disabled by default. A gpu-off/gpu-on script for the user stops one service and starts the other.
- Mac side, after 12-22: AETHER_MODEL_FALLBACK_URLS = [G16:8085, localhost:8080], and Standby changed so that any reachable remote counts as up (today Standby only checks the main G16 address).
- Why not needed yet / trigger: the Mac fallback just about copes today. The gain is Mac swap (about 4.2 GB, Mac fallback about 13 s per call), not speed. CPU generation is about 5-8 tok/s, and filling an 8k prompt takes 1-3 minutes. It is worth it if the user's CUDA sessions become frequent or Mac swap becomes the problem.
- G16 resources: about 6-7 GB RAM plus KV cache, about 8 threads, only while the GPU instance is stopped. Its CPU use competes with the user's CUDA project's data loading, so the thread cap and nice level matter.
- Downloads: none. Needs one ufw rule (Mac to 8085).
- Effort: small.
- Evidence: m37 (the model falls back to the Mac when the user stops it for CUDA), pain point 12 (swap 4-6 GB, first reply after unload about 24 s, missed ticks since 12-12 18:37).

3. Off-machine encrypted backup of Aether (value 3, ready now, no downloads)
- What: once a day the Mac makes a sealed keeper.snapshot and rsyncs it over the existing SSH to /srv/aether/keep. Two generations are kept, and one real restore from the G16 into a scratch directory is rehearsed. The G16 only stores ciphertext and runs nothing. No Shamir shares and no lease until there is a third node or a real migration: with only two machines, k-of-n sharing gives no protection.
- Why not needed yet / trigger: today there is no copy of Aether off the Mac at all, and distributed/replica.py is used only in evals. It matters the day the Mac fails or a migration starts. Taking the snapshot touches the DB, so automatic runs wait until after 12-22, or the user runs one by hand.
- G16 resources: disk only, a few GB to tens of GB. CPU and RAM negligible.
- Downloads: none. User decision: who holds the unseal key offline. If the key lives only on the Mac, the backup is useless when the Mac dies.
- Effort: small.
- Evidence: docs/m19.md Limits (the "nodes" are directories on the same Mac, never tested on a separate device, replicas are only one day fresh).

4. Offline encyclopedia: kiwix-serve with EN and ZH Wikipedia (value 3, ready now, small effort)
- What: kiwix-serve with the EN and ZH nopic ZIMs, behind a small keyed wrapper (search, article, title-exists) that only the Mac can reach. kiwix-serve has no auth of its own. No OpenCC: conversion to Traditional Chinese stays with the Mac's hant.swift (M32's Simplified-titles item is a one-line Mac fix).
- Why not needed yet / trigger: the online wiki and Wikidata (M32-M34) work. It becomes useful when the internet or gateway is down, when rate limits start to bite, when whole-article reads become frequent, or when goal-setting adds an existence check. After 12-22 it becomes the first backend of the web/ wiki provider, with the online wiki as fallback.
- G16 resources: CPU only, 200-500 MB RAM, about 55-70 GB of the 860 GB disk.
- Downloads (user must approve): about 60 GB of ZIMs from download.kiwix.org, plus kiwix-tools from apt. The apt version may lag the releases.
- Effort: small.
- Evidence: pain point 8 ('Sleep (Unix)' read for 睡眠; a goal named the non-existent bird 鴛鴦鴕 on 12-12). Already an open idea with the user. Caveat: Xapian full-text ranking is mediocre; the strength is title and alias lookup.

5. aether-gaze: multilingual image and video-frame index with SigLIP-2 (value 3, ready after approval)
- What: a batch SigLIP-2 multilingual embedder over data/images (4000 images) and the key video frames. It offers a keyed text-to-image search (Chinese or English) and a "does this image show X" score that counts only as weak evidence, never as a verdict. No OCR (VisionKit has it) and no image-to-image search (Vision featureprints have it). CLAP can be added to the same service later.
- Why not needed yet / trigger: no drive searches the library by meaning yet. After 12-22 it would be switched on by a recall step (sight, drawing, memory search) or by a grounding check in the sight and watching drives. The index can be built once now and left ready.
- G16 resources: CPU batch of 1-2 hours, 2-3 GB RAM while running, idle afterwards. The 4060 only in bursts while the model is unloaded. About 1 GB of index plus a mirror of about 505 MB of images (rsync).
- Downloads (user must approve): PyTorch CPU (about 800 MB) and a SigLIP-2 checkpoint (0.4-1.5 GB).
- Effort: medium.
- Evidence: M28/M35 (a 4000-image library seen one item at a time), pain point 3 (claims about what it saw), M10 (the vision classifier is hardly used).

6. Grounding checker (merged with aether-verify): exact matcher on the Mac first, NLI on the G16 second (highest value, 4, but mostly Mac-side)
- What: stage 1 (Mac, no downloads, no G16) checks quoted text and "the program printed X" claims with difflib against stored library passages and the 'saw' memories of real program output (stored since M36). It only writes data/verify/log.jsonl. It can be run offline over the long-run logs now, without touching the daemon, to get a baseline rate of invented quotes and outputs, and later it becomes the m36 honesty exam item. Stage 2 (G16, optional): a CPU NLI model (mDeBERTa-v3-base-xnli) adds an extra field for paraphrased claims, only after stage 1 shows inventions it misses.
- Why not needed yet / trigger: blocking or revising replies changes how Aether talks. It stays shadow-only until days of verdicts give a measured false-alarm rate on Traditional Chinese.
- Known limits: splitting a Chinese reply into claims is unsolved; NLI sees at most 512 tokens and judges first-person experience claims poorly; no ready ONNX export is certain.
- G16 resources (stage 2): CPU 2-4 threads, 1-1.5 GB RAM, under 2 GB disk.
- Downloads (stage 2, user must approve): onnxruntime or torch-cpu plus the NLI model (0.3-1.1 GB).
- Effort: small for stage 1, medium for stage 2.
- Evidence: pain point 3 (invented apply_stability_rules output and Austen quotes, 12-11 10:13; invented Origin of Species quotes, 12-11 14:16; its own line passed off as program output, 12-12 11:55), pain point 10 (a run printing only "Unknown" counted as success), m36 (honesty is not measured).
- Rank 6 is only for the G16 part. The Mac stage 1 is the highest-value item in the whole set.

7. aether-world3d: headless MuJoCo 3D physics (value 3, medium)
- What: a keyed service that takes lab/world.py-style "EXPERIMENT: kind params" lines for a few fixed 3D kinds (stacking, rolling, chain, cart-pole, 2-link arm). It returns numbers, one 600x400 PNG and an optional short clip. No HAL robot target and no RL yet.
- Why not needed yet / trigger: the 2D lab is enough today. After 12-22, lab/world.py would send the new kinds to it. HAL, robot and RL coupling (spec §56/§62/§66) is a separate, later decision.
- G16 resources: 1-4 cores, under 1 GB RAM. Rendering must be pinned to Mesa/iris EGL or done on the CPU with OSMesa. Otherwise EGL may open a context on the 4060, which has only about 1.5 GB free while the model is loaded.
- Downloads (user must approve): mujoco, numpy and imageio-ffmpeg (about 80 MB).
- Effort: medium.
- Evidence: lab/world.py is 2D with a 60 s cap and six kinds. Already an open idea with the user. It is unproven that the 9B model gets more out of 3D than out of 2D.

8. Heartbeat log on the G16, narrowed sentinel (value 2, small, no downloads)
- What: the Mac pushes a heartbeat every minute (drives tick, swap, where the model is running). The G16 writes jsonl and marks missed ticks and swap peaks, and longrun_check.py or the dashboard reads it. It only records and sends no messages.
- Busy check before a restart needs no service: it is a direct curl to G16:8080/slots with the existing key, written into the restart rule. That can start today, by hand.
- Why not needed yet / trigger: needed once runs go unwatched for longer after 12-22. The daemon's push waits for a restart after the long run.
- G16 resources: negligible. Downloads: none. Needs one more ufw rule and a systemd unit.
- Evidence: m37 l.37 (the restart check must ask the G16 too), pain point 12 (missed ticks under swap).

Resource fit: everything kept fits together in about 25 GB of free RAM (the big one, model-cpu at about 7 GB, runs only while the GPU instance is off). None of them needs the 4060's VRAM, so all keep running while the user runs CUDA. None uses the NPU. The NPU stays idle until the user approves OpenVINO; possible later uses are moving NLI, gaze or the embedders onto it.

D. RECOMMENDATION: BUILD FIRST
1. Retrieval organ, bge-m3 plus reranker (#1). Highest value of the G16 items, aimed at a measured weakness (cross-language recall 2/5). It reuses the built llama.cpp, so no new binaries. It can be filled and scored entirely in shadow during the long run. Needs approval for about 1.3 GB of GGUFs.
2. aether-model-cpu (#2). No downloads, small effort, and it matches how the user actually uses the machine (stopping the model for 1-2 hour CUDA sessions). Install the unit disabled now; the Mac side waits until after 12-22.
3. Off-machine encrypted backup (#3). No downloads, small effort, and today Aether has no off-machine copy at all. The user only needs to decide who holds the unseal key.
Alongside these, on the Mac with no G16 and no downloads: an offline run of the grounding checker's stage 1 over the existing logs, to get an invention-rate baseline before anyone decides on the G16 NLI stage.

E. NEEDS THE USER'S DECISION
- Downloads, each needing a yes: bge-m3 and reranker GGUFs (about 1.3 GB), Wikipedia ZIMs (about 60 GB), PyTorch CPU and SigLIP-2 (about 1.2-2.3 GB), MuJoCo stack (about 80 MB), NLI model and runtime (0.3-1.1 GB), OpenVINO if the NPU is to be used.
- New ufw rules and ports on the G16 (Mac only), and the unseal-key custody for the backup.
- Second model: aether-critic, or anything else on the Arc iGPU, needs the user to lift M31's "no second model" rule.
- Fine-tuning: LoRA stays the user's call. The experience trainer was dropped partly because its line with fine-tuning would have to be asked.
- Voice: Whisper on the NPU to transcribe library audio is not voice interaction, but it touches the no-voice rule, so ask. Nothing here builds speech interaction, news RSS or camera/live view.
- Bigger VM on the G16 via KVM: still an open separate question; the grader proposal does not justify it.
- Timing: all Mac-side wiring (recall switch, Standby change, fallback list, heartbeat push, backup schedule, web provider swap) waits until the long run ends on 12-22. Before then, the G16 side can only be installed and left idle or in shadow.
