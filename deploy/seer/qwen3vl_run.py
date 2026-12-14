#!/usr/bin/env python3
"""Ask Qwen3-VL-2B (OpenVINO IR, openvino_genai.VLMPipeline) to name each crop on the G16's iGPU (M41 round 2, arm B).

    OPENVINO_TELEMETRY_OPTOUT=1 NEO_CACHE_PERSISTENT=0 venv/bin/python -I qwen3vl_run.py --model dl/qwen3vl-2b-int4-ov \
        --crops crops --prompts qwen3vl_prompts.json --out run.json [--cache-dir cache-qwen] [--rounds 2] \
        [--busy SECONDS --ready FILE]

The service's runtime only (OpenVINO GenAI, numpy, Pillow). The device is the Intel iGPU picked by the service's
``pick_device`` and refused if its name is not Intel's integrated GPU. Each crop goes alone, as the eyes would ask, with
each prompt of the prompts file (the primary first); the answers are kept raw, for the Namer's ``clean_answer`` and the
scorer on the Mac (scripts/seer_qwen3vl_score.py). Then ``--rounds`` timed passes of the primary prompt, which must
give the same answers. ``--busy`` instead loads, touches ``--ready`` and names crops back to back for that long (the
load for the 9B's slowdown check). A thread reads the process's memory and its i915 DRM fdinfo, and the iGPU's clock and
rc6, every 0.25 s, without sudo.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from seer_service import pick_device  # noqa: E402

GT = "/sys/class/drm/card1"


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def drm_memory(fdinfo: dict[str, str]) -> dict[str, int]:
    """{drm-total-*/drm-resident-* key: KiB} from one i915 fdinfo, the values written as "<n> KiB" (or MiB)."""
    out = {}
    for key, value in fdinfo.items():
        if not key.startswith(("drm-total-", "drm-resident-")):
            continue
        parts = value.split()
        if not parts or not parts[0].isdigit():
            continue
        unit = parts[1] if len(parts) > 1 else ""
        out[key] = int(parts[0]) * {"MiB": 1024, "GiB": 1024 * 1024}.get(unit, 1 if unit == "KiB" else 1 / 1024)
    return {k: int(v) for k, v in out.items()}


class Sampler(threading.Thread):
    """Peak RSS and peak i915 memory of this process (summed over its DRM clients), the iGPU's clock and rc6 change."""

    def __init__(self, every: float = 0.25):
        super().__init__(daemon=True)
        self.every, self.stop, self.rows = every, threading.Event(), []
        self.peak = {"rss_kb": 0, "drm_kb": {}}

    def sample(self) -> dict:
        status = _read("/proc/self/status") or ""
        row = {"t": time.time(), "rss_kb": next((int(l.split()[1]) for l in status.splitlines()
                                                 if l.startswith("VmRSS")), 0),
               "mhz": _read(GT + "/gt_act_freq_mhz"), "rc6_ms": _read(GT + "/gt/gt0/rc6_residency_ms")}
        clients: dict[str, dict[str, int]] = {}
        try:
            for fd in os.listdir("/proc/self/fdinfo"):
                info = _read(f"/proc/self/fdinfo/{fd}") or ""
                if "drm-driver" not in info:
                    continue
                kv = {k.strip(): v.strip() for k, v in (l.split(":", 1) for l in info.splitlines() if ":" in l)}
                if kv.get("drm-driver") != "i915":
                    continue
                clients[kv.get("drm-client-id", fd)] = drm_memory(kv)
        except OSError:
            pass
        total: dict[str, int] = {}
        for mem in clients.values():
            for k, v in mem.items():
                total[k] = total.get(k, 0) + v
        row["drm_kb"] = total
        return row

    def run(self):
        while not self.stop.is_set():
            row = self.sample()
            self.rows.append(row)
            self.peak["rss_kb"] = max(self.peak["rss_kb"], row["rss_kb"])
            for k, v in row["drm_kb"].items():
                self.peak["drm_kb"][k] = max(self.peak["drm_kb"].get(k, 0), v)
            time.sleep(self.every)


def quantile(xs: list[float], f: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(f * (len(xs) - 1))))]


def timing(xs: list[float]) -> dict:
    return {"n": len(xs), "p50_s": round(quantile(xs, 0.5), 4), "p95_s": round(quantile(xs, 0.95), 4),
            "max_s": round(max(xs), 4)} if xs else {"n": 0}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--crops", type=Path, required=True)
    ap.add_argument("--prompts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="GPU")
    ap.add_argument("--cache-dir", type=Path, default=None, help="OpenVINO's model cache (none: compile every start)")
    ap.add_argument("--rounds", type=int, default=2, help="timed passes of the primary prompt after the first")
    ap.add_argument("--busy", type=float, default=0.0, help="name crops back to back for this many seconds, only")
    ap.add_argument("--ready", type=Path, default=None, help="touched once loaded (with --busy)")
    args = ap.parse_args(argv)

    import numpy as np
    import openvino as ov
    import openvino_genai as genai
    from PIL import Image

    spec = json.loads(args.prompts.read_text())
    order = [spec["primary"], *[k for k in spec["prompts"] if k != spec["primary"]]]
    gen = spec["generation"]

    core = ov.Core()
    dev = pick_device(core, args.device)
    name = str(core.get_property(dev, "FULL_DEVICE_NAME"))
    if not dev.startswith("GPU") or "Intel" not in name or "dGPU" in name:
        raise SystemExit(f"{dev} is {name}: refusing (the Intel iGPU only)")

    sampler = Sampler()
    sampler.start()
    props = {"CACHE_DIR": str(args.cache_dir)} if args.cache_dir else {}
    cache_files_before = len(list(args.cache_dir.glob("*"))) if args.cache_dir and args.cache_dir.exists() else 0
    t0 = time.perf_counter()
    pipe = genai.VLMPipeline(str(args.model), dev, **props)
    load_s = time.perf_counter() - t0
    rss_after_load = sampler.sample()

    config = pipe.get_generation_config()
    config.max_new_tokens = int(gen["max_new_tokens"])
    config.do_sample = bool(gen["do_sample"])

    crops = sorted(args.crops.glob("*.png"))
    images = {}
    for p in crops:
        with Image.open(p) as im:
            images[p.name] = ov.Tensor(np.ascontiguousarray(np.asarray(im.convert("RGB"), dtype=np.uint8)[None]))

    def ask(file: str, prompt: str) -> dict:
        t = time.perf_counter()
        res = pipe.generate(prompt, images=[images[file]], generation_config=config)
        wall = time.perf_counter() - t
        pm = res.perf_metrics
        return {"raw": res.texts[0], "seconds": round(wall, 4), "ttft_ms": round(pm.get_ttft().mean, 1),
                "input_tokens": int(pm.get_num_input_tokens()), "new_tokens": int(pm.get_num_generated_tokens())}

    out = {"device": dev, "device_name": name, "openvino_genai": genai.__version__, "model": str(args.model),
           "cache_dir": str(args.cache_dir) if args.cache_dir else None, "cache_files_before": cache_files_before,
           "load_s": round(load_s, 3), "rss_after_load_kb": rss_after_load["rss_kb"],
           "drm_after_load_kb": rss_after_load["drm_kb"], "generation": gen, "primary": spec["primary"]}

    if args.busy > 0:
        if args.ready:
            args.ready.write_text(str(time.time()))
        times, end, n = [], time.time() + args.busy, 0
        while time.time() < end:
            p = crops[n % len(crops)]
            times.append(ask(p.name, spec["prompts"][spec["primary"]])["seconds"])
            n += 1
        out["busy"] = {"seconds": args.busy, "started": float(args.ready.read_text()) if args.ready else None,
                       "ended": time.time(), **timing(times)}
    else:
        out["answers"] = {}
        out["first_pass"] = {}
        for key in order:
            prompt = spec["prompts"][key]
            rows = {p.name: ask(p.name, prompt) for p in crops}
            out["answers"][key] = rows
            secs = [r["seconds"] for r in rows.values()]
            out["first_pass"][key] = {"first_crop_s": secs[0], **timing(secs)}
            print(key, json.dumps(out["first_pass"][key]), flush=True)
        times, ttft, changed = [], [], []
        primary = spec["prompts"][spec["primary"]]
        for _ in range(args.rounds):
            for p in crops:
                r = ask(p.name, primary)
                times.append(r["seconds"])
                ttft.append(r["ttft_ms"] / 1000)
                if r["raw"] != out["answers"][spec["primary"]][p.name]["raw"]:
                    changed.append({"file": p.name, "again": r["raw"]})
        out["per_crop"] = {**timing(times), "ttft": timing(ttft), "changed_on_repeat": changed}
    sampler.stop.set()
    sampler.join()
    out["memory"] = {"peak_rss_kb": sampler.peak["rss_kb"], "peak_drm_kb": sampler.peak["drm_kb"],
                     "samples": len(sampler.rows)}
    mhz = [int(r["mhz"]) for r in sampler.rows if (r["mhz"] or "").isdigit()]
    rc6 = [(r["t"], int(r["rc6_ms"])) for r in sampler.rows if (r["rc6_ms"] or "").isdigit()]
    if mhz:
        out["igpu"] = {"mhz_p50": statistics.median(mhz), "mhz_max": max(mhz)}
    if len(rc6) > 1:
        span = (rc6[-1][0] - rc6[0][0]) * 1000
        out.setdefault("igpu", {})["out_of_rc6"] = round(1 - (rc6[-1][1] - rc6[0][1]) / span, 3) if span else None
    if args.cache_dir and args.cache_dir.exists():
        out["cache_bytes"] = sum(f.stat().st_size for f in args.cache_dir.rglob("*") if f.is_file())
    args.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "answers"}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
