#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import ctypes
import re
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

BASE_GAINS = [0.74, 0.70, 0.66, 0.62, 0.58, 0.54, 0.50, 0.46]
BASE_LENS = [f"RVB_DIFF{i}_LEN" for i in range(8)]
BASE_BUFS = [f"s_diff{i}" for i in range(8)]


@dataclass
class SweepRecord:
    diff_count: int
    t20_ms: float
    t40_ms: float
    t50_ms: float
    t60_ms: float
    centroid_ms: float
    density_200ms_pct: float
    peak: float
    sat_count: int


def make_variant_source(base_text: str, diff_count: int) -> str:
    if diff_count < 1 or diff_count > len(BASE_GAINS):
        raise ValueError("diff_count out of range")

    gains = ", ".join(f"{value:.2f}f" for value in BASE_GAINS[:diff_count])
    lens = "\n".join(f"    {name}," for name in BASE_LENS[:diff_count])
    bufs = ", ".join(BASE_BUFS[:diff_count])

    text = base_text
    text = re.sub(r"#define RVB_NUM_DIFF\s+\d+U", f"#define RVB_NUM_DIFF {diff_count}U", text)
    text = re.sub(
        r"static const float s_diff_gains\[RVB_NUM_DIFF\] = \{[^}]*\};",
        f"static const float s_diff_gains[RVB_NUM_DIFF] = {{{gains}}};",
        text,
        flags=re.S,
    )
    text = re.sub(
        r"static const uint16_t s_diff_lens\[RVB_NUM_DIFF\] = \{.*?\};",
        "static const uint16_t s_diff_lens[RVB_NUM_DIFF] = {\n"
        f"{lens}\n"
        "};",
        text,
        flags=re.S,
    )
    text = re.sub(
        r"static int16_t \*const s_diff_bufs\[RVB_NUM_DIFF\] = \{.*?\};",
        f"static int16_t *const s_diff_bufs[RVB_NUM_DIFF] = {{{bufs}}};",
        text,
        flags=re.S,
    )
    return text


def build_variant_dll(source_text: str, out_dir: Path, diff_count: int) -> Path:
    src_path = out_dir / f"reverb_fx_diff{diff_count}.c"
    dll_path = out_dir / f"reverb_diff{diff_count}.dll"
    src_path.write_text(source_text, encoding="utf-8")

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
        str(src_path),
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


def measure_variant(dll_path: Path, sample_rate_hz: int, wet: int, gain: int, killdry: int) -> SweepRecord:
    lib = ctypes.CDLL(str(dll_path))
    lib.rvb_init.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
    ]
    lib.rvb_set_safety.argtypes = [ctypes.c_uint16]
    lib.rvb_set_fx_mask.argtypes = [ctypes.c_uint32]
    lib.rvb_process_block.argtypes = [
        ctypes.POINTER(ctypes.c_int16),
        ctypes.POINTER(ctypes.c_int16),
        ctypes.c_uint32,
    ]
    lib.rvb_get_sat_count.restype = ctypes.c_uint32

    total_samples = sample_rate_hz * 6
    input_signal = np.zeros(total_samples, dtype=np.int16)
    input_signal[0] = 30000
    output_signal = np.empty_like(input_signal)

    fx_mask = (1 << 2) | (1 << 3)
    lib.rvb_init(
        ctypes.c_uint32(sample_rate_hz),
        ctypes.c_uint16(wet),
        ctypes.c_uint16(0),
        ctypes.c_uint16(gain),
        ctypes.c_uint16(0),
        ctypes.c_uint16(killdry),
    )
    lib.rvb_set_safety(ctypes.c_uint16(0))
    lib.rvb_set_fx_mask(ctypes.c_uint32(fx_mask))

    rc = lib.rvb_process_block(
        input_signal.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
        output_signal.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
        ctypes.c_uint32(total_samples),
    )
    if int(rc) != 0:
        raise RuntimeError(f"rvb_process_block failed: {rc}")

    a = np.abs(output_signal.astype(np.float64))
    peak = float(a.max())
    e = a * a
    energy_sum = float(e.sum())
    if energy_sum <= 1.0e-12:
        centroid_ms = 0.0
    else:
        centroid_ms = 1000.0 * float((np.arange(len(e), dtype=np.float64) * e).sum()) / (
            float(sample_rate_hz) * energy_sum
        )

    window = min(sample_rate_hz // 5, len(a))
    if window <= 0 or peak <= 0.0:
        density_200ms_pct = 0.0
    else:
        density_200ms_pct = float((a[:window] >= peak * 1.0e-3).mean() * 100.0)

    diff_count_match = re.search(r"diff(\d+)\.dll$", dll_path.name)
    if not diff_count_match:
        raise RuntimeError(f"invalid dll name: {dll_path.name}")
    diff_count = int(diff_count_match.group(1))

    return SweepRecord(
        diff_count=diff_count,
        t20_ms=tail_ms(a, peak, 20.0, sample_rate_hz),
        t40_ms=tail_ms(a, peak, 40.0, sample_rate_hz),
        t50_ms=tail_ms(a, peak, 50.0, sample_rate_hz),
        t60_ms=tail_ms(a, peak, 60.0, sample_rate_hz),
        centroid_ms=centroid_ms,
        density_200ms_pct=density_200ms_pct,
        peak=peak,
        sat_count=int(lib.rvb_get_sat_count()),
    )


def write_csv(records: list[SweepRecord], csv_path: Path) -> None:
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "diff_count",
                "t20_ms",
                "t40_ms",
                "t50_ms",
                "t60_ms",
                "centroid_ms",
                "density_200ms_pct",
                "peak",
                "sat_count",
            ]
        )
        for record in records:
            writer.writerow(
                [
                    record.diff_count,
                    f"{record.t20_ms:.6f}",
                    f"{record.t40_ms:.6f}",
                    f"{record.t50_ms:.6f}",
                    f"{record.t60_ms:.6f}",
                    f"{record.centroid_ms:.6f}",
                    f"{record.density_200ms_pct:.6f}",
                    f"{record.peak:.6f}",
                    record.sat_count,
                ]
            )


def map_xy(
    x: float,
    y: float,
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    left: float,
    top: float,
    width: float,
    height: float,
) -> tuple[float, float]:
    if x_max <= x_min:
        px = left
    else:
        px = left + width * (x - x_min) / (x_max - x_min)
    if y_max <= y_min:
        py = top + height
    else:
        py = top + height * (1.0 - (y - y_min) / (y_max - y_min))
    return px, py


def write_svg(records: list[SweepRecord], svg_path: Path) -> None:
    width = 980
    height = 620
    left = 80
    right = 40
    top = 60
    bottom = 90
    plot_w = width - left - right
    plot_h = height - top - bottom

    xs = [r.diff_count for r in records]
    x_min = min(xs)
    x_max = max(xs)
    y_values = []
    for r in records:
        y_values.extend([r.t20_ms, r.t40_ms, r.t50_ms, r.t60_ms, r.centroid_ms])
    y_min = 0.0
    y_max = max(y_values) * 1.15

    lines: list[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">')
    lines.append('<rect x="0" y="0" width="100%" height="100%" fill="white"/>')
    lines.append(
        '<text x="80" y="34" font-size="24" font-family="Segoe UI, Arial" fill="#111">Reverb Diffuser Sweep 4→8</text>'
    )
    lines.append(
        '<text x="80" y="54" font-size="14" font-family="Segoe UI, Arial" fill="#444">Impulse response metrics at 48kHz, wet=1200, gain=154, killdry=0</text>'
    )

    for i in range(0, 6):
        y_tick = y_min + (y_max - y_min) * i / 5.0
        _, py = map_xy(x_min, y_tick, x_min, x_max, y_min, y_max, left, top, plot_w, plot_h)
        lines.append(f'<line x1="{left}" y1="{py:.2f}" x2="{left + plot_w}" y2="{py:.2f}" stroke="#e6e6e6"/>')
        lines.append(
            f'<text x="{left - 10}" y="{py + 4:.2f}" text-anchor="end" font-size="12" font-family="Segoe UI, Arial" fill="#555">{y_tick:.0f} ms</text>'
        )

    lines.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}" stroke="#333"/>')
    lines.append(
        f'<line x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" y2="{top + plot_h}" stroke="#333"/>'
    )

    for r in records:
        px, py0 = map_xy(r.diff_count, 0.0, x_min, x_max, y_min, y_max, left, top, plot_w, plot_h)
        lines.append(f'<line x1="{px:.2f}" y1="{py0:.2f}" x2="{px:.2f}" y2="{py0 + 6:.2f}" stroke="#333"/>')
        lines.append(
            f'<text x="{px:.2f}" y="{py0 + 24:.2f}" text-anchor="middle" font-size="13" font-family="Segoe UI, Arial" fill="#333">{r.diff_count}</text>'
        )

    series = [
        ("T20", "#1f77b4", [r.t20_ms for r in records]),
        ("T40", "#2ca02c", [r.t40_ms for r in records]),
        ("T50", "#ff7f0e", [r.t50_ms for r in records]),
        ("T60", "#d62728", [r.t60_ms for r in records]),
        ("Centroid", "#9467bd", [r.centroid_ms for r in records]),
    ]

    legend_x = left + plot_w - 190
    legend_y = top + 10
    for idx, (name, color, values) in enumerate(series):
        pts = []
        for record, value in zip(records, values):
            px, py = map_xy(record.diff_count, value, x_min, x_max, y_min, y_max, left, top, plot_w, plot_h)
            pts.append((px, py))
        poly = " ".join(f"{px:.2f},{py:.2f}" for px, py in pts)
        lines.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="{poly}"/>')
        for px, py in pts:
            lines.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="3" fill="{color}"/>')
        ly = legend_y + idx * 24
        lines.append(f'<line x1="{legend_x}" y1="{ly}" x2="{legend_x + 24}" y2="{ly}" stroke="{color}" stroke-width="2.5"/>')
        lines.append(
            f'<text x="{legend_x + 32}" y="{ly + 4}" font-size="13" font-family="Segoe UI, Arial" fill="#222">{name}</text>'
        )

    lines.append(
        f'<text x="{left + plot_w / 2:.2f}" y="{height - 36}" text-anchor="middle" font-size="14" font-family="Segoe UI, Arial" fill="#222">Diffuser Stages</text>'
    )
    lines.append('</svg>')
    svg_path.write_text("\n".join(lines), encoding="utf-8")


def write_markdown(records: list[SweepRecord], md_path: Path, csv_path: Path, svg_path: Path) -> None:
    lines = []
    lines.append("# Reverb Diffuser Sweep 4→8")
    lines.append("")
    lines.append(f"- CSV: `{csv_path.name}`")
    lines.append(f"- SVG: `{svg_path.name}`")
    lines.append("")
    lines.append("| Stages | T20 ms | T40 ms | T50 ms | T60 ms | Centroid ms | Density 200ms % | Peak | SAT |")
    lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in records:
        lines.append(
            f"| {r.diff_count} | {r.t20_ms:.2f} | {r.t40_ms:.2f} | {r.t50_ms:.2f} | {r.t60_ms:.2f} | {r.centroid_ms:.2f} | {r.density_200ms_pct:.2f} | {r.peak:.0f} | {r.sat_count} |"
        )
    md_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantify and visualize diffuser stages from 4 to 8")
    parser.add_argument("--min", type=int, default=4)
    parser.add_argument("--max", type=int, default=8)
    parser.add_argument("--sample-rate", type=int, default=48000)
    parser.add_argument("--wet", type=int, default=1200)
    parser.add_argument("--gain", type=int, default=154)
    parser.add_argument("--killdry", type=int, default=0)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "logs")
    args = parser.parse_args()

    if args.min < 1 or args.max > 8 or args.min > args.max:
        raise SystemExit("invalid stage range")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = args.out_dir / f"diff_sweep_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    base_text = SRC_C.read_text(encoding="utf-8")
    records: list[SweepRecord] = []

    for diff_count in range(args.min, args.max + 1):
        variant = make_variant_source(base_text, diff_count)
        dll_path = build_variant_dll(variant, out_dir, diff_count)
        record = measure_variant(dll_path, args.sample_rate, args.wet, args.gain, args.killdry)
        records.append(record)

    records.sort(key=lambda r: r.diff_count)
    csv_path = out_dir / "diff_sweep_metrics.csv"
    svg_path = out_dir / "diff_sweep_plot.svg"
    md_path = out_dir / "diff_sweep_report.md"

    write_csv(records, csv_path)
    write_svg(records, svg_path)
    write_markdown(records, md_path, csv_path, svg_path)

    print(f"output_dir={out_dir}")
    for r in records:
        print(
            f"stages={r.diff_count} t20={r.t20_ms:.2f} t40={r.t40_ms:.2f} "
            f"t50={r.t50_ms:.2f} t60={r.t60_ms:.2f} centroid={r.centroid_ms:.2f} "
            f"density200={r.density_200ms_pct:.2f} peak={r.peak:.0f} sat={r.sat_count}"
        )


if __name__ == "__main__":
    main()
