#!/usr/bin/env python3
"""OmniParser v2's icon_caption to OpenVINO IR at 64x64, with transformers' own Florence-2 (M41, 12-14).

    HF_HUB_OFFLINE=1 python -I convert_icon_caption.py --src ~/aether-seer/dl/icon_caption \\
        --processor ~/aether-seer/dl/florence2-base --out ~/aether-seer/ir [--crops DIR] [--fp32]

No network and no remote code: the weights (model.safetensors) are read with safetensors, the model is
transformers' native ``Florence2ForConditionalGeneration`` built from a config written here (never
``trust_remote_code``; the download has no .py files and none are imported), and the tokenizer is read from its
tokenizer.json by the ``tokenizers`` library.

1. **Config.** icon_caption's config.json is the original (remote-code) layout: its vision part (DaViT:
   ``dim_embed``, ``depths``...) and text part (BART) are mapped to ``Florence2VisionConfig`` and ``BartConfig``.
2. **Weights.** The original names are mapped to the native ones (``remap``: the same renames as transformers'
   Florence-2 conversion: ``vision_tower.convs.N.proj`` -> ``model.vision_tower.convs.N.conv``, the ``PreNorm``
   wrappers' ``.fn.``/``.norm`` -> the blocks' ``norm1``/``norm2``, ``image_projection`` (a [1024, 768] matrix used as
   ``x @ W``) -> the projector's ``nn.Linear`` weight, transposed; ``language_model.model.*`` ->
   ``model.language_model.*``). Every weight of the native model must be filled, by a tensor of its shape, except
   the tied embeddings and the cosine table the model computes itself; every source tensor must be used, except the
   DaViT head that Florence-2 never runs. Anything else stops the conversion with the names listed.
3. **Reference.** ``model.generate`` as OmniParser calls it (the prompt ``<CAPTION>``, ``num_beams=1``,
   ``do_sample=False``, ``max_new_tokens=20``, and the rules the service applies, from the text config (the
   language model's own, which the original ``generate`` used) or else generation_config.json: one
   GenerationConfig made from the manifest's rules, also set as the model's own, so the reference and the service
   decode by the same rules), with the image tokens laid out as the original and the native processor both do (``<image>`` x N, then ``<s>What does the image describe?</s>``),
   on the crops given (``--crops``: the labelled set, tests/fixtures/seer/*.png) or drawn ones.
4. **Export.** ``encoder.xml``: pixels [B, 3, 64, 64] -> the language encoder's states (the image features and the
   prompt's embeddings joined inside); ``decoder.xml``: the ids so far [B, T] and those states -> the next token's
   logits [B, V] (no cache: 20 tokens). fp16 weights unless ``--fp32``.
5. **Check.** The IR, run by seer_service.py's own ``Engine`` (f32 compute, as the service) on the CPU and the Intel
   iGPU when there is one, must choose the reference's tokens for every crop; the largest logit difference at the
   first free step and the reference's captions are recorded.
6. **Manifest.** manifest.json: sha256 of every file, the image settings, the prompt's ids, the generation rules,
   the versions, the check's results. The service refuses files that do not match it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("OPENVINO_TELEMETRY_OPTOUT", "1")

HERE = Path(__file__).resolve().parent
SIDE = 64
PROMPT = "<CAPTION>"
PROMPT_TEXT = "What does the image describe?"   # the processor's prompt for <CAPTION>
MAX_NEW_TOKENS = 20
SUPPORTED = ("decoder_start_token_id", "eos_token_id", "pad_token_id", "forced_bos_token_id", "forced_eos_token_id",
             "no_repeat_ngram_size", "min_length")
# generation_config keys that change nothing in greedy decoding with these overrides
IGNORED = {"_from_model_config", "transformers_version", "bos_token_id", "num_beams", "early_stopping",
           "do_sample", "max_length", "max_new_tokens", "num_return_sequences", "use_cache", "output_scores",
           "return_dict_in_generate", "length_penalty", "num_beam_groups", "diversity_penalty", "temperature", "top_k",
           "top_p", "typical_p"}
NEUTRAL = {"repetition_penalty": 1.0, "encoder_no_repeat_ngram_size": 0, "bad_words_ids": None,
           "suppress_tokens": None, "begin_suppress_tokens": None, "forced_decoder_ids": None,
           "min_new_tokens": None, "exponential_decay_length_penalty": None, "sequence_bias": None,
           "renormalize_logits": False, "remove_invalid_values": False}

# original (remote-code) name -> native name, in order; the first that matches is used
RULES = [
    (r"^vision_tower\.convs\.(\d+)\.proj\.", r"model.vision_tower.convs.\1.conv."),
    (r"^vision_tower\.convs\.(\d+)\.norm\.", r"model.vision_tower.convs.\1.norm."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.(spatial|channel)_block\.conv([12])\.fn\.dw\.",
     r"model.vision_tower.blocks.\1.\2.\3_block.conv\4."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.spatial_block\.window_attn\.norm\.",
     r"model.vision_tower.blocks.\1.\2.spatial_block.norm1."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.spatial_block\.window_attn\.fn\.",
     r"model.vision_tower.blocks.\1.\2.spatial_block.window_attn."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.channel_block\.channel_attn\.norm\.",
     r"model.vision_tower.blocks.\1.\2.channel_block.norm1."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.channel_block\.channel_attn\.fn\.",
     r"model.vision_tower.blocks.\1.\2.channel_block.channel_attn."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.(spatial|channel)_block\.ffn\.norm\.",
     r"model.vision_tower.blocks.\1.\2.\3_block.norm2."),
    (r"^vision_tower\.blocks\.(\d+)\.(\d+)\.(spatial|channel)_block\.ffn\.fn\.net\.",
     r"model.vision_tower.blocks.\1.\2.\3_block.ffn."),
    (r"^image_projection$", "model.multi_modal_projector.image_projection.weight"),
    (r"^image_proj_norm\.", "model.multi_modal_projector.image_proj_norm."),
    (r"^image_pos_embed\.", "model.multi_modal_projector.image_position_embed."),
    (r"^visual_temporal_embed\.", "model.multi_modal_projector.visual_temporal_embed."),
    (r"^language_model\.model\.", "model.language_model."),
    (r"^language_model\.lm_head\.", "lm_head."),
]
DROPPED = [r"^vision_tower\.(norms|head|avgpool)\.", r"^language_model\.final_logits_bias$"]
TRANSPOSED = {"image_projection"}
# native weights that need no source tensor: tied to the shared embedding, or computed by the model itself
FILLED_BY_MODEL = [r"^lm_head\.weight$", r"^model\.language_model\.(encoder|decoder)\.embed_tokens\.weight$",
                   r"^model\.multi_modal_projector\.visual_temporal_embed\.pos_idx_to_embed$"]


def remap(names) -> tuple[dict[str, str], list[str]]:
    """{original: native} for every name a rule maps, and the names no rule maps (and none drops)."""
    out, left = {}, []
    for name in names:
        if any(re.search(p, name) for p in DROPPED):
            continue
        for pattern, repl in RULES:
            if re.search(pattern, name):
                out[name] = re.sub(pattern, repl, name)
                break
        else:
            left.append(name)
    return out, left


def native_vision(v: dict) -> dict:
    """The original DaViT config as ``Florence2VisionConfig``'s fields."""
    temporal = v.get("visual_temporal_embedding") or {}
    position = v.get("image_pos_embed") or {}
    sources = v.get("image_feature_source") or ["spatial_avg_pool", "temporal_avg_pool"]
    if list(sources) != ["spatial_avg_pool", "temporal_avg_pool"]:
        raise SystemExit(f"image_feature_source {sources}: the native projector pools spatial then temporal only")
    if temporal.get("type", "COSINE") != "COSINE" or position.get("type", "learned_abs_2d") != "learned_abs_2d":
        raise SystemExit("the native projector has cosine temporal and learned 2-D position embeddings only")
    return {"depths": list(v["depths"]), "patch_size": list(v["patch_size"]), "patch_stride": list(v["patch_stride"]),
            "patch_padding": list(v["patch_padding"]), "patch_prenorm": list(v["patch_prenorm"]),
            "embed_dim": list(v.get("dim_embed") or v.get("embed_dim")), "num_heads": list(v["num_heads"]),
            "num_groups": list(v["num_groups"]), "window_size": int(v["window_size"]),
            "drop_path_rate": float(v.get("drop_path_rate", 0.1)), "projection_dim": int(v["projection_dim"]),
            "max_temporal_embeddings": int(temporal.get("max_temporal_embeddings", 100)),
            "max_position_embeddings": int(position.get("max_pos_embeddings", 50))}


def _from_text(text: dict, key: str) -> bool:
    return text.get(key) is not None


def generation_rules(gen: dict, text: dict) -> dict:
    """The rules greedy decoding needs: the text config's first, generation_config.json's where it has none;
    SystemExit for any rule the service would not apply.

    12-14 (on the G16): the text config comes first because OmniParser's remote-code ``generate`` hands everything to
    ``language_model.generate``, whose GenerationConfig is made from the text config (``from_pretrained`` loads
    generation_config.json into the outer model only). icon_caption's generation_config.json says eos 1 and pad 0,
    which are ``<pad>`` and ``<s>`` in its BART vocabulary; decoding by it would run past ``</s>`` (2)."""
    odd = []
    for key, value in gen.items():
        if key in SUPPORTED or key in IGNORED:
            continue
        if key in NEUTRAL and value == NEUTRAL[key]:
            continue
        odd.append(f"{key}={value!r}")
    for key, value in text.items():   # the text config's own logits rules must be neutral too
        if key in NEUTRAL and value is not None and value != NEUTRAL[key]:
            odd.append(f"text_config.{key}={value!r}")
    if odd:
        raise SystemExit(f"generation rules the service does not apply: {', '.join(odd)}")
    rules = {k: text[k] if _from_text(text, k) else gen.get(k) for k in SUPPORTED}
    rules["max_new_tokens"] = MAX_NEW_TOKENS
    for k in ("decoder_start_token_id", "eos_token_id"):
        if rules.get(k) is None:
            raise SystemExit(f"no {k} in generation_config.json or the text config")
    return {k: v for k, v in rules.items() if v is not None}


def rule_sources(gen: dict, rules: dict, text: dict | None = None) -> dict:
    """Where each rule came from (12-14, review: recorded in the manifest)."""
    text = text or {}
    return {k: ("OmniParser" if k == "max_new_tokens" else "text_config" if _from_text(text, k)
                else "generation_config.json" if k in gen else "text_config")
            for k in rules}


def overruled(gen: dict, rules: dict) -> dict:
    """generation_config.json's values that the text config's overrule (recorded in the manifest)."""
    return {k: gen[k] for k in SUPPORTED if k in gen and k in rules and gen[k] != rules[k]}


def reference_settings(rules: dict) -> dict:
    """12-14 (review): the reference's GenerationConfig is made from the very rules the service applies (and set as
    the model's own, which ``generate`` fills unset values from), greedy, so the two decode by one set of rules."""
    return dict(rules, num_beams=1, do_sample=False)


def image_features(out):
    """The projected image features from ``get_image_features``, whatever this transformers returns (12-14, review):
    an output whose ``pooler_output`` is the projection (5.20.2, read on this Mac), a tuple (last_hidden_state,
    pooler_output), or the tensor itself (as 4.5x's native code returned). The caller checks the shape."""
    pooled = getattr(out, "pooler_output", None)
    if pooled is not None:
        return pooled
    if isinstance(out, (tuple, list)) and out:
        return out[1] if len(out) > 1 else out[0]
    if hasattr(out, "shape"):
        return out
    raise SystemExit(f"get_image_features returned {type(out).__name__}: no image features in it")


def hidden_states(out):
    """The vision tower's last hidden state: from an output's ``last_hidden_state``, a tuple's first, or a tensor."""
    states = getattr(out, "last_hidden_state", None)
    if states is not None:
        return states
    if isinstance(out, (tuple, list)) and out:
        return out[0]
    if hasattr(out, "shape"):
        return out
    raise SystemExit(f"the vision tower returned {type(out).__name__}: no hidden states in it")


def gpu_present(devices) -> bool:
    """Whether OpenVINO lists any GPU ("GPU", or "GPU.0", "GPU.1"... when there are several)."""
    return any(d == "GPU" or d.startswith("GPU.") for d in devices)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _service():
    import importlib.util
    spec = importlib.util.spec_from_file_location("seer_service", HERE / "seer_service.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _crops(folder: Path | None) -> list[tuple[str, bytes]]:
    if folder is not None:
        found = sorted(folder.glob("*.png"))
        if not found:
            raise SystemExit(f"no PNG in {folder}")
        return [(p.stem, p.read_bytes()) for p in found]
    import io

    from PIL import Image, ImageDraw
    out = []
    for k, draw in enumerate(("x", "square", "line", "circle", "plus", "triangle")):
        im = Image.new("RGB", (16, 16), (240, 240, 240))
        d = ImageDraw.Draw(im)
        {"x": lambda: (d.line((3, 3, 12, 12), fill=0, width=2), d.line((3, 12, 12, 3), fill=0, width=2)),
         "square": lambda: d.rectangle((3, 3, 12, 12), outline=0, width=2),
         "line": lambda: d.line((3, 12, 12, 12), fill=0, width=2),
         "circle": lambda: d.ellipse((3, 3, 12, 12), fill=(200, 30, 30)),
         "plus": lambda: (d.line((8, 3, 8, 12), fill=0, width=2), d.line((3, 8, 12, 8), fill=0, width=2)),
         "triangle": lambda: d.polygon([(4, 3), (12, 8), (4, 12)], fill=0)}[draw]()
        buf = io.BytesIO()
        im.resize((64, 64), Image.NEAREST).save(buf, format="PNG")
        out.append((f"drawn-{k}-{draw}", buf.getvalue()))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--src", type=Path, required=True, help="icon_caption: config.json, model.safetensors, ...")
    ap.add_argument("--processor", type=Path, required=True, help="florence2-base: tokenizer.json, preprocessor_config.json")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--crops", type=Path, help="PNG crops to check on (the labelled set)")
    ap.add_argument("--fp32", action="store_true", help="keep fp32 weights in the IR")
    args = ap.parse_args(argv)

    import numpy as np
    import openvino as ov
    import safetensors
    import tokenizers
    import torch
    import transformers
    from safetensors.torch import load_file
    from transformers import BartConfig, Florence2Config, Florence2ForConditionalGeneration, GenerationConfig
    from transformers.models.florence2.configuration_florence2 import Florence2VisionConfig

    torch.manual_seed(0)
    for folder in (args.src, args.processor):
        code = sorted(p.name for p in folder.glob("*.py"))
        if code:
            print(f"note: {folder} holds {code}; they are never imported")
    source_cfg = json.loads((args.src / "config.json").read_text())
    text = dict(source_cfg["text_config"])
    pre = json.loads((args.processor / "preprocessor_config.json").read_text())
    if pre.get("do_center_crop"):
        raise SystemExit("the processor center-crops: OmniParser's 64 px crops would not pass it as they are")

    # 1. the config
    bart_fields = set(BartConfig().to_dict())
    text_cfg = BartConfig(**{k: v for k, v in text.items() if k in bart_fields and k not in ("model_type", "architectures")})
    vision_cfg = Florence2VisionConfig(**native_vision(source_cfg["vision_config"]))
    config = Florence2Config(vision_config=vision_cfg.to_dict(), text_config=text_cfg.to_dict())
    config._attn_implementation = "eager"

    # 2. the weights
    weights = load_file(str(args.src / "model.safetensors"))
    names, left = remap(weights)
    if left:
        raise SystemExit("source tensors no rule maps:\n  " + "\n  ".join(sorted(left)[:60]))
    model = Florence2ForConditionalGeneration(config)
    if hasattr(model, "set_attn_implementation"):
        try:
            model.set_attn_implementation("eager")
        except Exception as exc:  # noqa: BLE001 - eager is the default for this model anyway
            print(f"note: eager attention not set: {exc}")
    target = model.state_dict()
    state, wrong = {}, []
    for old, new in names.items():
        tensor = weights[old]
        if old in TRANSPOSED:
            tensor = tensor.t().contiguous()
        if new not in target:
            if not any(re.search(p, new) for p in FILLED_BY_MODEL):   # a buffer the native model keeps out
                wrong.append(f"{old} -> {new}: no such native weight")
        elif tuple(target[new].shape) != tuple(tensor.shape):
            wrong.append(f"{old} -> {new}: {tuple(tensor.shape)} vs {tuple(target[new].shape)}")
        else:
            state[new] = tensor.to(target[new].dtype)
    missing = [k for k in target if k not in state and not any(re.search(p, k) for p in FILLED_BY_MODEL)]
    if wrong or missing:
        raise SystemExit("the weights do not fit the native model:\n  " + "\n  ".join(wrong[:40] + [
            f"{k}: no source tensor" for k in missing[:40]]))
    model.load_state_dict(state, strict=False)
    model.eval()
    shared = model.get_input_embeddings().weight
    head = weights.get("language_model.lm_head.weight")
    if head is not None and not torch.equal(head.to(shared.dtype), shared):
        raise SystemExit("icon_caption's lm_head is not its shared embedding; the native model ties them")
    if not torch.equal(model.lm_head.weight, shared):
        raise SystemExit("the native model's lm_head is not tied to the loaded embedding")
    bias = weights.get("language_model.final_logits_bias")
    if bias is not None and float(bias.abs().max()) != 0.0:
        raise SystemExit("icon_caption has a final_logits_bias; the native model has none")
    print(f"weights: {len(state)} tensors mapped from {len(weights)}")

    # the prompt and the generation rules
    tok = tokenizers.Tokenizer.from_file(str(args.processor / "tokenizer.json"))
    prompt_ids = tok.encode(PROMPT_TEXT).ids
    bos, eos = text_cfg.bos_token_id, text_cfg.eos_token_id
    if not prompt_ids or prompt_ids[0] != bos:
        prompt_ids = [bos] + prompt_ids
    if prompt_ids[-1] != eos:
        prompt_ids = prompt_ids + [eos]
    gen_raw = json.loads((args.src / "generation_config.json").read_text()) \
        if (args.src / "generation_config.json").exists() else {}
    rules = generation_rules(gen_raw, text)
    print(f"prompt ids {prompt_ids}; rules {rules}")
    if overruled(gen_raw, rules):
        print(f"note: generation_config.json's {overruled(gen_raw, rules)} are not the language model's; not used")

    service = _service()
    crops = _crops(args.crops)
    scale = float(pre.get("rescale_factor", 1 / 255))
    mean = np.array(pre.get("image_mean", [0.485, 0.456, 0.406]), dtype=np.float32).reshape(3, 1, 1)
    std = np.array(pre.get("image_std", [0.229, 0.224, 0.225]), dtype=np.float32).reshape(3, 1, 1)

    prep = service.Engine.__new__(service.Engine)   # the service's own preprocessing, without a model
    from PIL import Image
    prep.np, prep.Image, prep.scale, prep.mean, prep.std = np, Image, scale, mean, std
    pixels = np.stack([prep.pixels(png) for _, png in crops]).astype(np.float32)

    # 3. the reference: generate as OmniParser does, the image tokens where the processor puts them
    core = model.model
    with torch.no_grad():
        feats = image_features(core.get_image_features(torch.from_numpy(pixels[:1])))
        if feats.dim() != 3 or int(feats.shape[0]) != 1 or int(feats.shape[-1]) != int(text_cfg.d_model):
            raise SystemExit(f"image features of shape {tuple(feats.shape)}: not [1, N, {text_cfg.d_model}]")
        n_image = int(feats.shape[1])
        placeholder = int(text_cfg.pad_token_id)
        if placeholder in prompt_ids:
            raise SystemExit("the pad token is in the prompt; no free id for the image placeholders")
        model.config.image_token_id = placeholder
        gen_cfg = GenerationConfig(**reference_settings(rules))
        model.generation_config = gen_cfg   # what generate fills unset values from: the same rules, nothing more
        reference = []
        for k in range(len(crops)):
            ids = torch.tensor([[placeholder] * n_image + prompt_ids])
            outs = model.generate(input_ids=ids, pixel_values=torch.from_numpy(pixels[k:k + 1]),
                                  attention_mask=torch.ones_like(ids), generation_config=gen_cfg)
            seq = [int(t) for t in outs[0].tolist()]
            reference.append(seq[1:] if seq and seq[0] == rules["decoder_start_token_id"] else seq)
    print(f"reference: {n_image} image tokens a 64 px crop")

    # 4. the export
    class Encoder(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.core = core
            self.register_buffer("prompt", torch.tensor([prompt_ids], dtype=torch.long), persistent=False)

        def forward(self, pixel_values):
            image = self.core.multi_modal_projector(hidden_states(self.core.vision_tower(pixel_values)))
            words = self.core.get_input_embeddings()(self.prompt).expand(pixel_values.shape[0], -1, -1)
            embeds = torch.cat([image, words.to(image.dtype)], dim=1)
            # no mask: every crop has the same 64 px and the same prompt, so nothing is padding (as the ones the
            # processor gives)
            return self.core.language_model.encoder(inputs_embeds=embeds).last_hidden_state

    class Decoder(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.core, self.head = core, model.lm_head

        def forward(self, decoder_input_ids, encoder_hidden_states):
            out = self.core.language_model.decoder(input_ids=decoder_input_ids,
                                                   encoder_hidden_states=encoder_hidden_states, use_cache=False)
            return self.head(out.last_hidden_state[:, -1, :])

    args.out.mkdir(parents=True, exist_ok=True)
    encoder, decoder = Encoder().eval(), Decoder().eval()
    with torch.no_grad():
        example = torch.from_numpy(pixels[:2] if len(pixels) > 1 else pixels)
        states = encoder(example)
        ov_enc = ov.convert_model(encoder, example_input=(example,),
                                  input=[([-1, 3, SIDE, SIDE], ov.Type.f32)])
        ids = torch.tensor([[rules["decoder_start_token_id"], 0]] * example.shape[0])
        ov_dec = ov.convert_model(decoder, example_input=(ids, states),
                                  input=[([-1, -1], ov.Type.i64), ([-1, -1, int(states.shape[-1])], ov.Type.f32)])
    ov.save_model(ov_enc, str(args.out / "encoder.xml"), compress_to_fp16=not args.fp32)
    ov.save_model(ov_dec, str(args.out / "decoder.xml"), compress_to_fp16=not args.fp32)
    shutil.copy2(args.processor / "tokenizer.json", args.out / "tokenizer.json")
    for extra in ("LICENSE", "generation_config.json", "config.json"):
        if (args.src / extra).exists():
            shutil.copy2(args.src / extra, args.out / f"icon_caption.{extra}")
    shutil.copy2(args.processor / "preprocessor_config.json", args.out / "preprocessor_config.json")

    files = ("encoder.xml", "encoder.bin", "decoder.xml", "decoder.bin", "tokenizer.json")
    rev = hashlib.sha256("".join(sha256(args.out / f) for f in files).encode()).hexdigest()[:12]
    manifest = {"v": 1, "model": "OmniParser v2 icon_caption (Florence-2-base fine-tuned), MIT", "rev": rev,
                "image": {"side": SIDE, "resample": "bilinear", "rescale_factor": scale,
                          "image_mean": mean.ravel().tolist(), "image_std": std.ravel().tolist()},
                "prompt": PROMPT, "prompt_text": PROMPT_TEXT, "prompt_ids": prompt_ids, "image_tokens": n_image,
                "generation": rules, "generation_sources": rule_sources(gen_raw, rules, text),
                "generation_overruled": overruled(gen_raw, rules), "fp16": not args.fp32,
                "versions": {"python": sys.version.split()[0], "torch": torch.__version__,
                             "transformers": transformers.__version__, "tokenizers": tokenizers.__version__,
                             "safetensors": safetensors.__version__, "openvino": ov.__version__,
                             "numpy": np.__version__},
                "source": {"model.safetensors": sha256(args.src / "model.safetensors"),
                           "config.json": sha256(args.src / "config.json")},
                "files": {}}
    for name in sorted(p.name for p in args.out.iterdir() if p.is_file() and p.name != "manifest.json"):
        manifest["files"][name] = sha256(args.out / name)
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")

    # 5. the check: the service's own engine on the IR, against the reference
    results = {}
    # 12-14 (on the G16): the devices are named GPU.0 (the Arc iGPU) and GPU.1 (the RTX 4060), never a bare "GPU";
    # the engine's "GPU" is the integrated Intel one, picked by name (pick_device), never the 4060
    devices = ["CPU"] + (["GPU"] if gpu_present(ov.Core().available_devices) else [])
    for device in devices:
        engine = service.Engine(args.out, device=device, cache_dir=None)
        engine.load()
        started = time.perf_counter()
        got = []
        for k in range(0, len(pixels), service.RUN_BATCH):
            got.extend(engine.generate(pixels[k:k + service.RUN_BATCH]))
        seconds = time.perf_counter() - started
        same = sum(1 for (ids, _), want in zip(got, reference) if ids == want)
        start = [rules["decoder_start_token_id"], rules.get("forced_bos_token_id", 0)]
        # 12-14 (on the G16): the decoder was traced at 2 ids; the longest prefix decoding can reach (1 + 20) is
        # checked as well, so a causal mask fixed at the traced length would show
        longest = (start + [t for want in reference for t in want[1:]] * MAX_NEW_TOKENS)[:1 + MAX_NEW_TOKENS]
        diffs = {}
        for label, prefix in (("first", start), ("longest", longest)):
            ids_np = np.array([prefix], dtype=np.int64)
            got_logits = engine.decoder([ids_np, engine.encoder([pixels[:1]])[engine.encoder.output(0)]])[
                engine.decoder.output(0)]
            with torch.no_grad():
                want_logits = decoder(torch.from_numpy(ids_np), encoder(torch.from_numpy(pixels[:1]))).numpy()
            diffs[label] = float(np.abs(got_logits - want_logits).max())
        results[device] = {"device": engine.device, "precision": engine.precision, "same_tokens": same,
                           "crops": len(crops), "seconds_per_crop": round(seconds / len(crops), 4),
                           "max_logit_diff": diffs["first"], "max_logit_diff_longest": diffs["longest"],
                           "longest_ids": len(longest)}
        for (name, _), (ids, score), want in list(zip(crops, got, reference))[:60]:
            mark = "=" if ids == want else "!"
            print(f"{device} {mark} {name}: {engine.detok.decode(ids)!r} ({score:.2f})"
                  + ("" if ids == want else f" vs reference {engine.detok.decode(want)!r}"))
    manifest["verified"] = {"when": time.strftime("%Y-%m-%d %H:%M"), "crops": [n for n, _ in crops],
                            "reference": {n: engine.detok.decode(want) for (n, _), want in zip(crops, reference)},
                            "results": results}
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(json.dumps(results, indent=1))
    bad = [d for d, r in results.items() if r["same_tokens"] != r["crops"]]
    if bad:
        print(f"the IR chose other tokens than the reference on {bad}: look before using it")
        return 1
    print(f"ok: {args.out} (rev {rev})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
