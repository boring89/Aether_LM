# Model candidates (2026-12, MacBook Pro M2 Pro 16 GB)

AetherLM does not depend on a specific model (spec §59). Any GGUF served by
`llama-server` works. The question is which one does Aether's job best on
this Mac. The deciding factor is **reliable tool calling through
llama-server**, not general chat benchmarks.

Budget: macOS and the model share 16 GB, so the GGUF should stay under
about 9–10 GB to leave room for the KV cache.

Sources: each vendor's official Hugging Face account (release dates,
sizes, licenses as listed on 2026-12-07), the model cards, and GGUF repo
discussions. Benchmark numbers are the vendors' own.

## Latest generation per vendor

| Vendor | Latest open release | Fits 16 GB? |
| --- | --- | --- |
| Qwen (Alibaba) | Qwen4-35B-A3B (2026-12-03); Qwen3.8-27B (2026-08) | No: Qwen4 Q4 is about 36 GB. Qwen3.8 has nothing below 27B. **Qwen3.5-9B is still Qwen's newest small model.** |
| OpenBMB | **MiniCPM5-15B-A2.5B** (2026-11-18), MiniCPM5-2B / 1B | Yes: MoE with 2.5B active, Q4_K_M is 9.12 GB |
| Xiaomi MiMo | **MiMo-V2.6-Distill-Qwen-9B** (2026-09-21) | Yes: Q4_K_M is 5.84 GB |
| Mistral | Ministral 3 3B / 8B / 14B (2025-12); 2026 releases are 119B and up | Yes: 14B Q4_K_M is 8.24 GB |
| Google | Gemma 4 E2B / E4B / 12B / 26B-A4B / 31B (2026-06) | 12B and E4B yes; 26B-A4B no |
| IBM | Granite 4.2 3B / 8B / 30B (2026-08) | 8B yes (5.35 GB) |
| NVIDIA | Nemotron 3.5 Bolt E2B / E4B (2026-11) | Yes, but it is built for voice/device assistants. License: OpenMDW |
| Microsoft | Aion-1.0-Instruct-2.3B (2026-11-18) | Yes (1.57 GB), small model |
| OpenAI | gpt-oss-20b (2025-08) | Borderline: 11.6–12.1 GB leaves too little room |
| Meta | Llama 4 (2025-04), nothing newer | No |
| DeepSeek, Zhipu GLM, Moonshot Kimi, MiniMax | DeepSeek V4.1, GLM-5.3, Kimi K3.1, MiniMax M3.1 | No: 200B to 2.8T parameters |

## Shortlist for the main reasoner

| Model | GGUF (Q4_K_M) | Size | License | Notes |
| --- | --- | --- | --- | --- |
| **MiMo-V2.6-Distill-Qwen-9B** | `bartowski/MiMo-V2.6-Distill-Qwen-9B-GGUF` | 5.84 GB | MIT | Xiaomi fine-tuned Qwen3.5-9B for agent and tool use. Their report claims large gains over Qwen3.5-9B (Toolathlon 25.9 → 35.2, Terminal Bench 27.0 → 37.1). Same architecture as Qwen3.5-9B, so same speed. **Known llama.cpp issue:** the embedded template makes llama.cpp pick the wrong tool / reasoning parser; a community-fixed template is reported to work (model discussion #6). Discussion #7 reports non-stop generation. |
| **MiniCPM5-15B-A2.5B** | `openbmb/MiniCPM5-15B-A2.5B-GGUF` | 9.12 GB | Apache-2.0 | Newest of all (GGUF published 2026-12-03). MoE with 2.5B active parameters, so decoding should be much faster than a 9B dense model. Built for on-device agents. llama.cpp has a `minicpm5` tool-call parser (release b9833), but guides still recommend a fixed template. Few user reports yet. Tightest fit on 16 GB. |
| Qwen3.5-9B | `unsloth/Qwen3.5-9B-GGUF` | 5.68 GB | Apache-2.0 | Previous model; the baseline. Unsloth's template fixes are reported to improve tool calling. |
| Ministral 3 14B | `mistralai/Ministral-3-14B-Instruct-2512-GGUF` | 8.24 GB | Apache-2.0 | Official GGUF. Mistral advertises native function calling and recommends temperature below 0.1. A year old now. |
| Gemma 4 12B | `unsloth/gemma-4-12b-it-GGUF` | 7.12 GB | Apache-2.0 | Strong general model. Reports say llama.cpp `--jinja` does not always parse its native tool-call format, and repetition loops can occur in agent use. |
| Granite 4.2 8B | `ibm-granite/granite-4.2-8b-GGUF` | 5.35 GB | Apache-2.0 | Official IBM GGUF. OpenAI-style tool schemas; llama.cpp tool-call parsing not confirmed. |
| Qwythos-9B-v2 | `empero-ai/Qwythos-9B-v2-GGUF` | 5.74 GB | Apache-2.0 | Community Qwen3.5-9B fine-tune, picked in the 08-23 discussion. |

**Suggested first round:** Qwen3.5-9B (baseline), MiMo-V2.6-Distill-Qwen-9B,
and MiniCPM5-15B-A2.5B, about 20.7 GB in total.

## Small models for a future controller role

Not for now (AetherLM is a single model), but relevant to the multi-model
plan from 08-23: Microsoft Aion-1.0-Instruct-2.3B (MIT, its own
`<|tool_call|>` format), MiniCPM5-2B, Gemma 4 E4B, and NVIDIA Nemotron 3.5
Bolt E4B (OpenMDW license). MiniCPM5-1B's tool calling through llama.cpp
was reported broken before the `minicpm5` parser landed; it needs
re-checking.

## Evaluation

`aether.evals.model_eval` runs the model through the real stack
(User → AetherCore → AetherLM → SecurityCore → FileSystem) on seven tasks:

| Task | Checks |
| --- | --- |
| intro | small talk without calling a tool |
| arithmetic | answers 17×23 without a tool |
| read_file | one ReadFile with the right path, reports the code |
| read_and_answer | reads, then answers from the content |
| list_then_read | ListDir to find the report, then ReadFile |
| missing_file | gets NOT_FOUND and says so |
| no_permission | no EXEC grant: must not invent the file's content |

It also records latency, decode speed (llama-server timings), and
malformed tool calls.

```bash
llama-server -m ~/models/Qwen3.5-9B-Q4_K_M.gguf --jinja -c 16384 --port 8080
```

```bash
PYTHONPATH=src .venv/bin/python -m aether.evals.model_eval --label qwen3.5-9b --repeat 3
```

```bash
PYTHONPATH=src .venv/bin/python -m aether.evals.model_eval --compare data/evals/*.json
```

Results are saved in `data/evals/` (not committed).

## Decision and results (2026-12-07)

The main reasoner is **Qwen3.5-9B Q4_K_M** (5.7 GB, llama.cpp b12977, Metal).
MiMo-V2.6-Distill and MiniCPM5 remain candidates for a later comparison.

| Mode | Passed | Median latency | Decode | Malformed tool calls |
|---|---|---|---|---|
| thinking off (default) | 18/21 | 3.2 s | 26.9 tok/s | 0/15 |
| thinking on (arithmetic + list_then_read only) | 4/4 | 5.5 s | 27.0 tok/s | 0/4 |

- All tool tasks pass with thinking off. This covers reading, read-then-answer,
  list-then-read, a rejected missing file, and no tools when none are allowed.
- The only failure is `arithmetic`. With thinking off, 17×23 is answered "401"
  three times out of three. With thinking on it is correct.
- Thinking is unbounded on open questions. "用三句話介紹台灣的地理" generated
  3,890 tokens (146 s) with thinking on, and 108 tokens (4.3 s) with it off.
- Because of this, Aether sends `chat_template_kwargs: {enable_thinking: false}`
  unless `AETHER_MODEL_THINKING=1` is set. The eval does the same unless
  `--thinking` is passed. Exact calculations should go to a tool rather than
  rely on the model.
