# Model candidates (2026-12, MacBook Pro M2 Pro 16 GB)

AetherLM does not depend on a specific model (spec §59). Any GGUF served by
`llama-server` works. The question is which one does Aether's job best on
this Mac. The deciding factor is **reliable tool calling through
llama-server**, not general chat benchmarks.

## Shortlist

| Model | GGUF (Q4_K_M) | Size | License | Notes |
| --- | --- | --- | --- | --- |
| Qwen3.5-9B | `unsloth/Qwen3.5-9B-GGUF` · `Qwen3.5-9B-Q4_K_M.gguf` | 5.68 GB | Apache-2.0 | Previous model (baseline). Unsloth's chat-template fixes are reported to improve tool calling. Reasoning is off by default on the small models. |
| Qwythos-9B-v2 | `empero-ai/Qwythos-9B-v2-GGUF` · `Qwythos-9B-v2-Q4_K_M.gguf` | 5.74 GB | Apache-2.0 | Community fine-tune of Qwen3.5-9B by empero-ai (based on their Claude-Mythos distill). Picked in the 08-23 discussion for reasoning and fewer loops. Uses the Qwen3.5 tool-call format. An MTP variant also exists (5.90 GB). |
| Granite 4.2 8B | `ibm-granite/granite-4.2-8b-GGUF` · `granite-4.2-8b-Q4_K_M.gguf` | 5.35 GB | Apache-2.0 | Official IBM GGUF (updated 2026-11-30). IBM documents tool calling with OpenAI-style schemas; llama.cpp tool-call parsing not confirmed. |
| Gemma 4 12B | `unsloth/gemma-4-12b-it-GGUF` · `gemma-4-12b-it-Q4_K_M.gguf` | 7.12 GB | Apache-2.0 | Strongest general model that fits, but the tightest on 16 GB. Reports say llama.cpp `--jinja` does not always parse its native tool-call format, and repetition loops can occur in agent use. |

Left out for now:

- **MiniCPM5-1B**: good fit for the planned small "controller" role, but its
  maintainers recommend SGLang or vLLM for tool calling. Through llama.cpp,
  tool calling is reported as not working.
- Anything above ~12B at Q4: too tight next to macOS on 16 GB.

All of this comes from model cards, Hugging Face listings and community
reports, not independent tests. That is what the evaluation below is for.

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
