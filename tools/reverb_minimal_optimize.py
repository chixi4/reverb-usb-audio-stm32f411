#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ctypes
import csv
import itertools
import math
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parent.parent
BRIDGE_C = ROOT / "tools" / "reverb_native" / "reverb_native_bridge.c"
SRC_C = ROOT / "src" / "usb_audio" / "reverb_fx.c"
INCLUDE_DIR = ROOT / "include"
OUT_ROOT = ROOT / "logs"


@dataclass
class EvalResult:
    wet: int
    gain: int
    killdry: int
    diff: tuple[int, int, int, int, int, int, int, int]
    t60_ms: float
    centroid_ms: float
    early_density_pct: float
    smoothness: float
    sat_count: int
    score: float


def build_dll(out_dir: Path) -> Path:
    dll_path = out_dir / "reverb_minimal_opt.dll"
    cmd = [
        sys.executable,
        "-m",
        "ziglang",
        "cc",
        "-shared",
        "-O3",
        "-std=c11",
        "-ffp-contract=off",
        "-fno-fast-math",
        "-I",
        str(INCLUDE_DIR),
        "-o",
        str(dll_path),
        str(BRIDGE_C),
        str(SRC_C),
    ]
    subprocess.run(cmd, check=True, cwd=str(ROOT), capture_output=True)
    return dll_path


def tail_ms(a: np.ndarray, peak: float, db: float, sample_rate_hz: int) -> float:
    if peak <= 0.0:
        return 0.0
    threshold = peak * (10.0 ** (-db / 20.0))
    idx = np.where(a >= threshold)[0]
    if idx.size == 0:
        return 0.0
    return 1000.0 * float(int(idx[-1])) / float(sample_rate_hz)


def centroid_ms(a: np.ndarray, sample_rate_hz: int) -> float:
    e = a * a
    s = float(e.sum())
    if s <= 1.0e-12:
        return 0.0
    idx = np.arange(len(e), dtype=np.float64)
    return 1000.0 * float((idx * e).sum()) / (float(sample_rate_hz) * s)


def early_density(a: np.ndarray, peak: float, sample_rate_hz: int) -> float:
    if peak <= 0.0:
        return 0.0
    window = min(sample_rate_hz // 4, len(a))
    if window <= 0:
        return 0.0
    return float((a[:window] >= peak * 1.0e-3).mean() * 100.0)


def smoothness_metric(a: np.ndarray) -> float:
    eps = 1.0e-12
    env = np.sqrt(np.maximum(eps, np.convolve(a * a, np.ones(64) / 64.0, mode="same")))
    d = np.diff(np.log(np.maximum(eps, env)))
    return float(np.mean(np.abs(d)))


def load_lib(dll_path: Path):
    lib = ctypes.CDLL(str(dll_path))
    lib.rvb_init.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
    ]
    lib.rvb_set_fx_mask.argtypes = [ctypes.c_uint32]
    lib.rvb_set_safety.argtypes = [ctypes.c_uint16]
    lib.rvb_set_diff_gain.argtypes = [ctypes.c_uint8, ctypes.c_uint16]
    lib.rvb_process_block.argtypes = [
        ctypes.POINTER(ctypes.c_int16),
        ctypes.POINTER(ctypes.c_int16),
        ctypes.c_uint32,
    ]
    lib.rvb_get_sat_count.restype = ctypes.c_uint32
    return lib


def eval_one(
    lib,
    sample_rate: int,
    wet: int,
    gain: int,
    killdry: int,
    diff: tuple[int, int, int, int, int, int, int, int],
    target_t60_ms: float,
) -> EvalResult:
    n = sample_rate * 6
    x = np.zeros(n, dtype=np.int16)
    x[0] = 30000
    y = np.empty_like(x)

    lib.rvb_init(sample_rate, wet, 0, gain, 0, killdry)
    lib.rvb_set_safety(0)
    lib.rvb_set_fx_mask((1 << 2) | (1 << 3))
    for i, g in enumerate(diff):
        lib.rvb_set_diff_gain(i, g)

    rc = lib.rvb_process_block(
        x.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
        y.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
        ctypes.c_uint32(n),
    )
    if int(rc) != 0:
        raise RuntimeError(f"rvb_process_block failed: {rc}")

    a = np.abs(y.astype(np.float64))
    peak = float(a.max())
    t60 = tail_ms(a, peak, 60.0, sample_rate)
    cent = centroid_ms(a, sample_rate)
    dens = early_density(a, peak, sample_rate)
    sm = smoothness_metric(a)
    sat = int(lib.rvb_get_sat_count())

    t60_penalty = abs(t60 - target_t60_ms) / max(50.0, target_t60_ms)
    cent_target = target_t60_ms * 0.45
    cent_penalty = abs(cent - cent_target) / max(50.0, cent_target)
    dens_penalty = abs(dens - 55.0) / 55.0
    sat_penalty = 5.0 if sat > 0 else 0.0

    score = (1.8 * t60_penalty) + (1.0 * cent_penalty) + (1.2 * sm) + (0.7 * dens_penalty) + sat_penalty

    return EvalResult(
        wet=wet,
        gain=gain,
        killdry=killdry,
        diff=diff,
        t60_ms=t60,
        centroid_ms=cent,
        early_density_pct=dens,
        smoothness=sm,
        sat_count=sat,
        score=score,
    )


def write_report(results: list[EvalResult], out_dir: Path, target_t60_ms: float) -> tuple[Path, Path]:
    csv_path = out_dir / "minimal_opt_results.csv"
    md_path = out_dir / "minimal_opt_report.md"

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "score",
                "wet",
                "gain",
                "killdry",
                "d0",
                "d1",
                "d2",
                "d3",
                "d4",
                "d5",
                "d6",
                "d7",
                "t60_ms",
                "centroid_ms",
                "early_density_pct",
                "smoothness",
                "sat_count",
            ]
        )
        for r in results:
            w.writerow(
                [
                    f"{r.score:.6f}",
                    r.wet,
                    r.gain,
                    r.killdry,
                    *r.diff,
                    f"{r.t60_ms:.6f}",
                    f"{r.centroid_ms:.6f}",
                    f"{r.early_density_pct:.6f}",
                    f"{r.smoothness:.6f}",
                    r.sat_count,
                ]
            )

    best = results[0]
    lines = []
    lines.append("# Minimal Reverb Optimization Report")
    lines.append("")
    lines.append(f"- target_t60_ms: {target_t60_ms:.2f}")
    lines.append(f"- best_score: {best.score:.6f}")
    lines.append(f"- best_wet: {best.wet}")
    lines.append(f"- best_gain: {best.gain}")
    lines.append(f"- best_killdry: {best.killdry}")
    lines.append(f"- best_diff: {list(best.diff)}")
    lines.append(f"- best_t60_ms: {best.t60_ms:.2f}")
    lines.append(f"- best_centroid_ms: {best.centroid_ms:.2f}")
    lines.append(f"- best_early_density_pct: {best.early_density_pct:.2f}")
    lines.append(f"- best_smoothness: {best.smoothness:.6f}")
    lines.append(f"- best_sat_count: {best.sat_count}")
    lines.append("")
    lines.append("## Top 10")
    lines.append("")
    lines.append("| rank | score | wet | gain | killdry | d0..d7 | t60_ms | centroid_ms | density% | smoothness | sat |")
    lines.append("|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|")
    for i, r in enumerate(results[:10], 1):
        lines.append(
            f"| {i} | {r.score:.4f} | {r.wet} | {r.gain} | {r.killdry} | {list(r.diff)} | "
            f"{r.t60_ms:.2f} | {r.centroid_ms:.2f} | {r.early_density_pct:.2f} | {r.smoothness:.5f} | {r.sat_count} |"
        )

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return csv_path, md_path


def parse_int_list(text: str) -> list[int]:
    vals = [int(x.strip()) for x in text.split(",") if x.strip()]
    if not vals:
        raise ValueError("empty list")
    return vals


def main() -> None:
    p = argparse.ArgumentParser(description="Optimize minimal reverb params with objective metrics")
    p.add_argument("--target-t60-ms", type=float, default=1200.0)
    p.add_argument("--sample-rate", type=int, default=48000)
    p.add_argument("--wet-grid", type=str, default="850,900,950,1000,1050,1100,1150,1200")
    p.add_argument("--gain-grid", type=str, default="150,160,170,180,190,200")
    p.add_argument("--killdry-grid", type=str, default="0")
    p.add_argument("--shape-grid", type=str, default="0,20,40,60,80")
    p.add_argument("--step-grid", type=str, default="35,45,55,65")
    p.add_argument("--base-grid", type=str, default="760,800,840,880")
    p.add_argument("--topk", type=int, default=80)
    p.add_argument("--out-dir", type=Path, default=OUT_ROOT)
    args = p.parse_args()

    wet_grid = parse_int_list(args.wet_grid)
    gain_grid = parse_int_list(args.gain_grid)
    killdry_grid = parse_int_list(args.killdry_grid)
    shape_grid = parse_int_list(args.shape_grid)
    step_grid = parse_int_list(args.step_grid)
    base_grid = parse_int_list(args.base_grid)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = args.out_dir / f"minimal_opt_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    dll_path = build_dll(out_dir)
    lib = load_lib(dll_path)

    diff_pool = []
    for base, step, shape in itertools.product(base_grid, step_grid, shape_grid):
        vals = [base - step * i + (shape * i * i) // 10 for i in range(8)]
        vals = [max(200, min(950, int(v))) for v in vals]
        if not all(vals[i] >= vals[i + 1] for i in range(7)):
            continue
        diff_pool.append(tuple(vals))
    diff_pool = sorted(set(diff_pool))

    candidates = list(itertools.product(wet_grid, gain_grid, killdry_grid, diff_pool))
    results: list[EvalResult] = []
    for idx, (wet, gain, killdry, diff) in enumerate(candidates, 1):
        r = eval_one(lib, args.sample_rate, wet, gain, killdry, diff, args.target_t60_ms)
        results.append(r)
        if idx % 100 == 0:
            print(f"{idx}/{len(candidates)}")

    results.sort(key=lambda r: r.score)
    top = results[: max(1, args.topk)]
    csv_path, md_path = write_report(top, out_dir, args.target_t60_ms)

    best = top[0]
    print(f"best score={best.score:.6f} wet={best.wet} gain={best.gain} killdry={best.killdry}")
    print(f"best diff={list(best.diff)}")
    print(f"best t60={best.t60_ms:.2f}ms centroid={best.centroid_ms:.2f}ms density={best.early_density_pct:.2f}%")
    print(f"csv={csv_path}")
    print(f"report={md_path}")


if __name__ == "__main__":
    main()

