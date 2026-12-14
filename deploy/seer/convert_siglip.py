#!/usr/bin/env python3
"""Convert google/siglip2-base-patch16-224 to OpenVINO IR for the seer's zero-shot namer (M41 round 2, arm A, 12-14).

    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPENVINO_TELEMETRY_OPTOUT=1 \
        convert-venv/bin/python -I convert_siglip.py --src dl/siglip2-base --words siglip_words.json \
        --out ir-siglip --crops crops [--device GPU.0]

Offline, no remote code: the checkpoint is transformers' own ``SiglipModel`` (model_type ``siglip``; the fixed-224
SigLIP2 checkpoints use the SigLIP architecture). Writes into ``--out``:

- ``vision.xml/.bin``: pixel_values [N, 3, 224, 224] -> image_embeds [N, 768] (the MAP head's pooled output,
  not normalised);
- ``text.xml/.bin``: input_ids [N, 64] -> text_embeds [N, 768] (last token's state through the head, not normalised);
- ``words.json``: the word list with every prompt's input ids (Gemma tokenizer, EOS added, padded with 0 to 64, as
  SiglipProcessor with ``padding="max_length"``), ``logit_scale`` (already exp'd) and ``logit_bias``;
- ``text_embeds.npy``: [words, 768] float32, PyTorch's text embeddings, each prompt normalised, averaged over the
  templates, normalised again (the namer's class embeddings);
- ``manifest.json``: sha256s, versions and the check's numbers.

The check: the IR's image embeddings against PyTorch's on every crop in ``--crops`` (CPU, and ``--device`` if
given: an Intel iGPU only, by its FULL_DEVICE_NAME), and its text embeddings for every prompt; the cosine of each
pair and the top-1 word of each crop must agree. Preprocessing is numpy (the processor's rule, below), compared once
with SiglipImageProcessor when it loads.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

SIDE = 224
MAX_LEN = 64


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pixels(path: Path, np, Image):
    """SiglipImageProcessor's rule: RGB, resized to 224x224 bilinear, x/255, (x - 0.5) / 0.5, channels first."""
    with Image.open(path) as im:
        im = im.convert("RGB").resize((SIDE, SIDE), Image.BILINEAR)
        arr = np.asarray(im, dtype=np.float32).transpose(2, 0, 1) / 255.0
    return (arr - 0.5) / 0.5


def prompts(words: dict) -> list[tuple[int, str]]:
    """(word index, prompt) for every word and template."""
    out = []
    for i, w in enumerate(words["words"]):
        text = w.get("text") or w["name"]
        for t in words["templates"]:
            out.append((i, t.format(text)))
    return out


def class_embeds(np, emb, owners, n):
    """Each prompt normalised, averaged per word, normalised again."""
    emb = emb / np.linalg.norm(emb, axis=1, keepdims=True)
    out = np.zeros((n, emb.shape[1]), dtype=np.float32)
    for row, i in zip(emb, owners):
        out[i] += row
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def igpu(core, dev: str) -> str:
    name = str(core.get_property(dev, "FULL_DEVICE_NAME"))
    if "Intel" not in name or "dGPU" in name:
        raise SystemExit(f"{dev} is {name!r}, not the Intel iGPU: refusing")
    return name


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--words", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--crops", type=Path, required=True)
    ap.add_argument("--device", default="", help="also check on this device (an Intel iGPU, e.g. GPU.0)")
    ap.add_argument("--fp32", action="store_true", help="keep the IR's weights in f32 (default: compressed to f16)")
    args = ap.parse_args(argv)

    import numpy as np
    import openvino as ov
    import torch
    import transformers
    from PIL import Image
    from transformers import AutoTokenizer, SiglipModel

    torch.set_grad_enabled(False)
    args.out.mkdir(parents=True, exist_ok=True)
    words = json.loads(args.words.read_text())
    model = SiglipModel.from_pretrained(args.src, dtype=torch.float32, local_files_only=True).eval()
    tok = AutoTokenizer.from_pretrained(args.src, local_files_only=True)
    scale = float(model.logit_scale.exp())
    bias = float(model.logit_bias)

    # --- tokens
    pr = prompts(words)
    enc = tok([p for _, p in pr], padding="max_length", max_length=MAX_LEN, truncation=True, return_tensors="np")
    ids = enc["input_ids"].astype(np.int64)
    eos = tok.eos_token_id
    assert all(eos in row for row in ids), "a prompt has no EOS (truncated or not added)"

    # --- PyTorch reference
    class Vision(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m.vision_model

        def forward(self, pixel_values):
            return self.m(pixel_values=pixel_values).pooler_output

    class Text(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m.text_model

        def forward(self, input_ids):
            return self.m(input_ids=input_ids).pooler_output

    vision, text = Vision(model).eval(), Text(model).eval()
    crops = sorted(args.crops.glob("*.png"))
    px = np.stack([pixels(p, np, Image) for p in crops])
    ref_img = vision(torch.from_numpy(px)).numpy()
    ref_txt = np.concatenate([text(torch.from_numpy(ids[i:i + 32])).numpy() for i in range(0, len(ids), 32)])
    # transformers' own path, as a check on the wrappers
    full = model(input_ids=torch.from_numpy(ids[:3]), pixel_values=torch.from_numpy(px[:2]))
    ok_wrap = float(np.abs(full.image_embeds.numpy() - ref_img[:2] / np.linalg.norm(ref_img[:2], axis=1, keepdims=True)).max())
    ok_wrap_t = float(np.abs(full.text_embeds.numpy() - ref_txt[:3] / np.linalg.norm(ref_txt[:3], axis=1, keepdims=True)).max())
    proc_diff = None
    try:
        from transformers import SiglipImageProcessor
        ip = SiglipImageProcessor.from_pretrained(args.src, local_files_only=True)
        with Image.open(crops[0]) as im:
            theirs = ip(images=im.convert("RGB"), return_tensors="np")["pixel_values"][0]
        proc_diff = float(np.abs(theirs - px[0]).max())
    except Exception as e:  # noqa: BLE001 - only a cross-check
        proc_diff = f"not run: {type(e).__name__}: {e}"[:200]

    # --- export
    ov_v = ov.convert_model(vision, example_input=torch.from_numpy(px[:2]),
                            input=[("pixel_values", [-1, 3, SIDE, SIDE], ov.Type.f32)])
    ov_t = ov.convert_model(text, example_input=torch.from_numpy(ids[:2]),
                            input=[("input_ids", [-1, MAX_LEN], ov.Type.i64)])
    ov_v.outputs[0].get_tensor().set_names({"image_embeds"})
    ov_t.outputs[0].get_tensor().set_names({"text_embeds"})
    ov.save_model(ov_v, args.out / "vision.xml", compress_to_fp16=not args.fp32)
    ov.save_model(ov_t, args.out / "text.xml", compress_to_fp16=not args.fp32)

    cls = class_embeds(np, ref_txt, [i for i, _ in pr], len(words["words"]))
    np.save(args.out / "text_embeds.npy", cls)
    (args.out / "words.json").write_text(json.dumps({
        "templates": words["templates"], "rule": words["rule"], "words": words["words"],
        "prompts": [{"word": i, "text": p, "ids": [int(x) for x in row if x != tok.pad_token_id]}
                    for (i, p), row in zip(pr, ids)],
        "pad_id": int(tok.pad_token_id), "max_len": MAX_LEN, "logit_scale": scale, "logit_bias": bias,
    }, indent=1, ensure_ascii=False) + "\n")

    # --- check
    def cos(a, b):
        a = a / np.linalg.norm(a, axis=1, keepdims=True)
        b = b / np.linalg.norm(b, axis=1, keepdims=True)
        return (a * b).sum(1)

    core = ov.Core()
    checks = {}
    ref_top = (ref_img / np.linalg.norm(ref_img, axis=1, keepdims=True) @ cls.T).argmax(1)
    devices = ["CPU"] + ([args.device] if args.device else [])
    for dev in devices:
        cfg = {}
        if dev != "CPU":
            name = igpu(core, dev)
            cfg = {"INFERENCE_PRECISION_HINT": "f32"}
        else:
            name = str(core.get_property("CPU", "FULL_DEVICE_NAME"))
        for prec in (["f32"] if dev == "CPU" else ["f32", "f16"]):
            c = dict(cfg)
            if dev != "CPU":
                c["INFERENCE_PRECISION_HINT"] = prec
            cv = core.compile_model(args.out / "vision.xml", dev, c)
            ct = core.compile_model(args.out / "text.xml", dev, c)
            img = np.concatenate([cv(px[i:i + 8])[0] for i in range(0, len(px), 8)])
            txt = np.concatenate([ct(ids[i:i + 32])[0] for i in range(0, len(ids), 32)])
            ir_cls = class_embeds(np, txt, [i for i, _ in pr], len(words["words"]))
            top = (img / np.linalg.norm(img, axis=1, keepdims=True) @ ir_cls.T).argmax(1)
            ci, ct_ = cos(img, ref_img), cos(txt, ref_txt)
            checks[f"{dev}/{prec}"] = {
                "device_name": name, "image_cos_min": float(ci.min()), "text_cos_min": float(ct_.min()),
                "image_maxabs": float(np.abs(img - ref_img).max()), "top1_same": int((top == ref_top).sum()),
                "crops": len(crops)}
            print(dev, prec, checks[f"{dev}/{prec}"], flush=True)
            del cv, ct
    ok = all(v["top1_same"] == v["crops"] and v["image_cos_min"] > 0.999 and v["text_cos_min"] > 0.999
             for k, v in checks.items() if k.endswith("f32"))
    manifest = {
        "model": "google/siglip2-base-patch16-224", "src_sha256": sha256(args.src / "model.safetensors"),
        "words_sha256": sha256(args.words), "transformers": transformers.__version__, "torch": torch.__version__,
        "openvino": ov.__version__, "weights": "f32" if args.fp32 else "f16",
        "files": {f: sha256(args.out / f) for f in ("vision.xml", "vision.bin", "text.xml", "text.bin",
                                                       "words.json", "text_embeds.npy")},
        "logit_scale": scale, "logit_bias": bias, "wrapper_vs_model": [ok_wrap, ok_wrap_t],
        "processor_vs_numpy": proc_diff, "check": checks, "ok": ok,
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print("ok" if ok else "MISMATCH", json.dumps({k: manifest[k] for k in ("logit_scale", "logit_bias",
                                                                        "wrapper_vs_model", "processor_vs_numpy")}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
