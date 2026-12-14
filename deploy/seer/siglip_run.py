#!/usr/bin/env python3
"""Run the SigLIP2 zero-shot namer over a folder of crops on the G16's iGPU (M41 round 2, arm A, 12-14).

    OPENVINO_TELEMETRY_OPTOUT=1 venv/bin/python -I siglip_run.py --ir ir-siglip --crops crops --out siglip_out.json \
        [--device GPU] [--precision f32] [--rounds 5]

The service's runtime only (OpenVINO, numpy, Pillow). The class embeddings are computed once by the text IR from the
prompts' stored ids (and compared with the converter's PyTorch ones), then each crop goes alone through the vision
IR, as the eyes would ask: the time per crop is preprocessing + inference + the softmax, text precomputed. Writes
every crop's top 5 (word, probability) and the logits' top-1 margin, so any threshold can be scored apart
(scripts/seer_siglip_score.py on the Mac).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from seer_service import compile_config, pick_device  # noqa: E402

SIDE = 224


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ir", type=Path, required=True)
    ap.add_argument("--crops", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="GPU")
    ap.add_argument("--precision", default="f32")
    ap.add_argument("--rounds", type=int, default=5, help="timed passes over the crops after the first")
    ap.add_argument("--no-reject", action="store_true", help="drop the reject entries from the softmax")
    args = ap.parse_args(argv)

    import numpy as np
    import openvino as ov
    from PIL import Image

    core = ov.Core()
    dev = pick_device(core, args.device)
    name = str(core.get_property(dev, "FULL_DEVICE_NAME"))
    if dev.startswith("GPU") and ("Intel" not in name or "dGPU" in name):
        raise SystemExit(f"{dev} is {name}: refusing")
    cfg = compile_config(args.precision) if dev.startswith("GPU") else {"PERFORMANCE_HINT": "LATENCY"}
    meta = json.loads((args.ir / "words.json").read_text())
    words = meta["words"]
    keep = [i for i, w in enumerate(words) if not (args.no_reject and w.get("reject"))]

    t0 = time.perf_counter()
    vision = core.compile_model(args.ir / "vision.xml", dev, cfg)
    text = core.compile_model(args.ir / "text.xml", dev, cfg)
    t_compile = time.perf_counter() - t0
    ids = np.full((len(meta["prompts"]), meta["max_len"]), meta["pad_id"], dtype=np.int64)
    for r, p in enumerate(meta["prompts"]):
        ids[r, :len(p["ids"])] = p["ids"]
    t0 = time.perf_counter()
    emb = np.concatenate([text(ids[i:i + 32])[0] for i in range(0, len(ids), 32)])
    emb = emb / np.linalg.norm(emb, axis=1, keepdims=True)
    cls = np.zeros((len(words), emb.shape[1]), dtype=np.float32)
    for row, p in zip(emb, meta["prompts"]):
        cls[p["word"]] += row
    cls /= np.linalg.norm(cls, axis=1, keepdims=True)
    t_text = time.perf_counter() - t0
    ref = np.load(args.ir / "text_embeds.npy")
    text_cos_min = float((cls * ref).sum(1).min())
    cls = cls[keep]
    scale, bias = meta["logit_scale"], meta["logit_bias"]

    def name_one(path: Path):
        with Image.open(path) as im:
            im = im.convert("RGB").resize((SIDE, SIDE), Image.BILINEAR)
            px = (np.asarray(im, dtype=np.float32).transpose(2, 0, 1) / 255.0 - 0.5) / 0.5
        v = vision(px[None])[0][0]
        v = v / np.linalg.norm(v)
        logits = scale * (cls @ v) + bias
        z = np.exp(logits - logits.max())
        prob = z / z.sum()
        order = np.argsort(-prob)[:5]
        return [(int(keep[j]), float(prob[j]), float(logits[j])) for j in order]

    crops = sorted(args.crops.glob("*.png"))
    first = [time.perf_counter()]
    answers = {}
    for p in crops:
        t = time.perf_counter()
        answers[p.name] = name_one(p)
        first.append(time.perf_counter() - t)
    times = []
    for _ in range(args.rounds):
        for p in crops:
            t = time.perf_counter()
            again = name_one(p)
            times.append(time.perf_counter() - t)
            assert again[0][0] == answers[p.name][0][0]
    times.sort()

    def q(xs, f):
        return xs[min(len(xs) - 1, int(round(f * (len(xs) - 1))))]

    out = {
        "device": dev, "device_name": name, "precision": args.precision, "reject_entries": not args.no_reject,
        "compile_s": round(t_compile, 3), "text_embed_s": round(t_text, 3), "text_ir_vs_torch_cos_min": text_cos_min,
        "first_pass": {"first_crop_s": round(first[1], 4), "p50_s": round(statistics.median(first[1:]), 4)},
        "per_crop": {"n": len(times), "p50_s": round(q(times, 0.5), 4), "p95_s": round(q(times, 0.95), 4),
                     "max_s": round(times[-1], 4)},
        "crops": {k: [{"word": words[i]["name"], "text": words[i].get("text") or words[i]["name"],
                       "reject": bool(words[i].get("reject")), "prob": round(pr, 4), "logit": round(lg, 3)}
                      for i, pr, lg in v] for k, v in answers.items()},
    }
    args.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: out[k] for k in out if k != "crops"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
