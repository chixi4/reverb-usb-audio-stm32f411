#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    from pyocd.core.helpers import ConnectHelper
except Exception:
    ConnectHelper = None

MAX_WET_DECAY = 1200
MAX_TAIL = 1200
MIN_GAIN = 40
MAX_GAIN = 400
MAX_BOOL = 1
MAX_LOG_LINES = 500

FX_ITEMS = [
    ("input_dc", "Input DC Block", 0),
    ("predelay", "Pre-delay", 1),
    ("early", "Early Reflections", 2),
    ("diffuser", "Diffuser", 3),
    ("modulation", "Modulation", 4),
    ("feedback", "Feedback", 5),
    ("tone", "Tone", 6),
    ("output_dc", "Output DC Block", 7),
    ("noise_gate", "Noise Gate", 8),
    ("adaptive_norm", "Adaptive Norm", 9),
    ("washout", "Washout", 10),
    ("limiter", "Limiter", 11),
]

FX_ALL_MASK = (1 << len(FX_ITEMS)) - 1
FX_DEFAULT_MASK = (1 << 2) | (1 << 3) | (1 << 6)

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_OVERRIDE_HEADER = PROJECT_ROOT / "include" / "reverb_defaults_override.h"

REQ_SYMBOLS = {
    "wet_target": "g_reverb_wet_target",
    "decay_target": "g_reverb_decay_target",
    "gain_target": "g_reverb_gain_target",
    "tail_target": "g_reverb_tail_target",
    "killdry_target": "g_reverb_killdry_target",
    "safety_target": "g_reverb_safety_target",
    "fx_mask_target": "g_reverb_fx_mask_target",
    "wet_applied": "g_reverb_wet_applied",
    "decay_applied": "g_reverb_decay_applied",
    "gain_applied": "g_reverb_gain_applied",
    "tail_applied": "g_reverb_tail_applied",
    "killdry_applied": "g_reverb_killdry_applied",
    "safety_applied": "g_reverb_safety_applied",
    "fx_mask_applied": "g_reverb_fx_mask_applied",
    "seq": "g_reverb_ctrl_seq",
    "ack": "g_reverb_ctrl_ack",
    "underruns": "g_underruns",
    "overruns": "g_overruns",
    "ppm": "g_dbg_rs_step_ppm",
    "sat": "g_reverb_sat_count",
    "ring": "g_usb_audio_ring_level_hw",
    "usb_pkts": "g_dbg_usb_packets",
}


def find_default_elf() -> Path:
    preferred = PROJECT_ROOT / ".pio" / "build" / "usb_audio" / "firmware.elf"
    if preferred.exists():
        return preferred
    build_root = PROJECT_ROOT / ".pio" / "build"
    if build_root.exists():
        for cand in sorted(build_root.glob("*/firmware.elf")):
            if cand.exists():
                return cand
    return preferred


def find_nm_exe() -> str:
    home = Path.home()
    candidates = [
        home / ".platformio" / "packages" / "toolchain-gccarmnoneeabi" / "bin" / "arm-none-eabi-nm.exe",
        home / ".platformio" / "packages" / "toolchain-gccarmnoneeabi" / "bin" / "arm-none-eabi-nm",
    ]
    for exe in candidates:
        if exe.exists():
            return str(exe)
    return "arm-none-eabi-nm"


def load_symbols(elf_path: Path) -> dict[str, int]:
    nm = find_nm_exe()
    p = subprocess.run([nm, "-n", str(elf_path)], capture_output=True, text=True, check=True)
    all_symbols: dict[str, int] = {}
    for line in p.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        try:
            addr = int(parts[0], 16)
        except ValueError:
            continue
        all_symbols[parts[2]] = addr

    out: dict[str, int] = {}
    missing = []
    for key, sym in REQ_SYMBOLS.items():
        if sym in all_symbols:
            out[key] = all_symbols[sym]
        else:
            missing.append(sym)
    if missing:
        raise RuntimeError("ELF missing symbols: " + ", ".join(missing))
    return out


def clamp(v: int, lo: int, hi: int) -> int:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def to_s32(v: int) -> int:
    v &= 0xFFFFFFFF
    if v & 0x80000000:
        return v - 0x100000000
    return v


def _fmt_u16(value: int) -> str:
    return f"{int(value) & 0xFFFF}U"


def _fmt_u32_hex(value: int) -> str:
    return f"0x{(int(value) & 0xFFFFFFFF):X}UL"


def write_default_override_header(path: Path, *, wet: int, decay: int, gain: int, tail: int, killdry: int, safety: int, fx_mask: int) -> None:
    content = (
        "#pragma once\n"
        "\n"
        "#undef REVERB_DEFAULT_WET\n"
        f"#define REVERB_DEFAULT_WET {_fmt_u16(wet)}\n"
        "#undef REVERB_DEFAULT_DECAY\n"
        f"#define REVERB_DEFAULT_DECAY {_fmt_u16(decay)}\n"
        "#undef REVERB_DEFAULT_GAIN\n"
        f"#define REVERB_DEFAULT_GAIN {_fmt_u16(gain)}\n"
        "#undef REVERB_DEFAULT_TAIL\n"
        f"#define REVERB_DEFAULT_TAIL {_fmt_u16(tail)}\n"
        "#undef REVERB_DEFAULT_KILLDRY\n"
        f"#define REVERB_DEFAULT_KILLDRY {_fmt_u16(killdry)}\n"
        "#undef REVERB_DEFAULT_SAFETY\n"
        f"#define REVERB_DEFAULT_SAFETY {_fmt_u16(safety)}\n"
        "#undef REVERB_FX_DEFAULT_MASK\n"
        f"#define REVERB_FX_DEFAULT_MASK {_fmt_u32_hex(fx_mask)}\n"
    )
    path.write_text(content, encoding="utf-8")


def run_pio_upload_usb_audio(project_root: Path) -> subprocess.CompletedProcess:
    pio_exe = Path.home() / ".platformio" / "penv" / "Scripts" / "pio.exe"
    if pio_exe.exists():
        cmd = [str(pio_exe), "run", "-e", "usb_audio", "-t", "upload"]
    else:
        cmd = ["pio", "run", "-e", "usb_audio", "-t", "upload"]
    return subprocess.run(cmd, cwd=str(project_root), capture_output=True, text=True)


class App:
    def __init__(self, root: tk.Tk, probe: str, target: str, elf: Path):
        self.root = root
        self.session = None
        self.target = None
        self.syms: dict[str, int] | None = None
        self.apply_job = None
        self.poll_job = None
        self.is_flashing_defaults = False

        self.root.title("Reverb Control Studio")
        self.root.geometry("1260x820")
        self.root.minsize(1060, 680)

        self.probe_var = tk.StringVar(value=probe)
        self.target_name_var = tk.StringVar(value=target)
        self.elf_var = tk.StringVar(value=str(elf))

        self.status_var = tk.StringVar(value="Disconnected")
        self.seq_var = tk.StringVar(value="ACK/SEQ --/--")
        self.metrics_var = tk.StringVar(value="UR -- | OV -- | SAT -- | PPM -- | RING -- | PKT --")
        self.fx_info_var = tk.StringVar(value="FX mask --")

        self.wet_var = tk.IntVar(value=100)
        self.decay_var = tk.IntVar(value=0)
        self.tail_var = tk.IntVar(value=1200)
        self.gain_var = tk.IntVar(value=170)
        self.killdry_var = tk.IntVar(value=1)
        self.safety_var = tk.IntVar(value=0)

        self.applied_wet_var = tk.IntVar(value=0)
        self.applied_decay_var = tk.IntVar(value=0)
        self.applied_tail_var = tk.IntVar(value=0)
        self.applied_gain_var = tk.IntVar(value=0)
        self.applied_killdry_var = tk.IntVar(value=0)
        self.applied_safety_var = tk.IntVar(value=0)
        self.applied_fx_mask_var = tk.StringVar(value="0x000")

        self.switch_vars: dict[str, tk.IntVar] = {}
        for key, _label, bit in FX_ITEMS:
            self.switch_vars[key] = tk.IntVar(value=1 if ((FX_DEFAULT_MASK >> bit) & 1) else 0)

        self._build_ui()
        self._sync_param_labels()
        self._sync_fx_summary()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self.root, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=3)
        root.columnconfigure(1, weight=3)
        root.columnconfigure(2, weight=4)
        root.rowconfigure(1, weight=1)

        title = ttk.Frame(root)
        title.grid(row=0, column=0, columnspan=3, sticky="we", pady=(0, 8))
        title.columnconfigure(0, weight=1)
        ttk.Label(title, text="STM32 Reverb Real-time Control", font=("Segoe UI", 14, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(title, textvariable=self.status_var).grid(row=0, column=1, sticky="e")

        left = ttk.LabelFrame(root, text="Connection", padding=10)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(1, weight=1)

        ttk.Label(left, text="Probe").grid(row=0, column=0, sticky="w")
        ttk.Entry(left, textvariable=self.probe_var).grid(row=0, column=1, sticky="we", padx=(6, 0))
        ttk.Label(left, text="Target").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(left, textvariable=self.target_name_var).grid(row=1, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Label(left, text="ELF").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(left, textvariable=self.elf_var).grid(row=2, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Button(left, text="Browse", command=self.pick_elf).grid(row=3, column=1, sticky="e", pady=(6, 0))

        btn_row1 = ttk.Frame(left)
        btn_row1.grid(row=4, column=0, columnspan=2, sticky="we", pady=(10, 0))
        ttk.Button(btn_row1, text="Connect", command=self.connect).pack(side="left")
        ttk.Button(btn_row1, text="Disconnect", command=self.disconnect).pack(side="left", padx=(6, 0))
        ttk.Button(btn_row1, text="Pull From Board", command=self.pull_from_board).pack(side="left", padx=(6, 0))

        btn_row2 = ttk.Frame(left)
        btn_row2.grid(row=5, column=0, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Button(btn_row2, text="Load Built-in Defaults", command=self.set_default_profile).pack(side="left")
        ttk.Button(btn_row2, text="Set Current as Default + Flash", command=self.flash_current_as_default).pack(
            side="left", padx=(6, 0)
        )

        mid = ttk.LabelFrame(root, text="Parameters", padding=10)
        mid.grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        mid.columnconfigure(1, weight=1)

        self.wet_label = self._add_slider(mid, 0, "Wet", self.wet_var, 0, MAX_WET_DECAY)
        self.decay_label = self._add_slider(mid, 1, "Decay", self.decay_var, 0, MAX_WET_DECAY)
        self.tail_label = self._add_slider(mid, 2, "Tail (延时长度)", self.tail_var, 0, MAX_TAIL)
        self.gain_label = self._add_slider(mid, 3, "Gain", self.gain_var, MIN_GAIN, MAX_GAIN)

        chk = ttk.Frame(mid)
        chk.grid(row=8, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Checkbutton(chk, text="KillDry", variable=self.killdry_var, command=self.on_control_changed).pack(side="left")
        ttk.Checkbutton(chk, text="Safety", variable=self.safety_var, command=self.on_control_changed).pack(
            side="left", padx=(12, 0)
        )

        fx = ttk.LabelFrame(root, text="FX Modules", padding=10)
        fx.grid(row=1, column=2, sticky="nsew")
        fx.columnconfigure(0, weight=1)
        fx.columnconfigure(1, weight=1)

        ttk.Label(fx, textvariable=self.fx_info_var).grid(row=0, column=0, columnspan=2, sticky="w")
        for idx, (key, text, _bit) in enumerate(FX_ITEMS):
            r = 1 + (idx // 2)
            c = idx % 2
            ttk.Checkbutton(fx, text=text, variable=self.switch_vars[key], command=self.on_control_changed).grid(
                row=r, column=c, sticky="w", padx=(0, 8), pady=(2, 0)
            )

        fx_btns = ttk.Frame(fx)
        fx_btns.grid(row=1 + ((len(FX_ITEMS) + 1) // 2), column=0, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Button(fx_btns, text="All On", command=lambda: self.set_mask(FX_ALL_MASK)).pack(side="left")
        ttk.Button(fx_btns, text="All Off", command=lambda: self.set_mask(0)).pack(side="left", padx=(6, 0))
        ttk.Button(fx_btns, text="Default", command=lambda: self.set_mask(FX_DEFAULT_MASK)).pack(side="left", padx=(6, 0))

        metrics = ttk.LabelFrame(root, text="Live Status", padding=10)
        metrics.grid(row=2, column=0, columnspan=3, sticky="we", pady=(8, 0))
        metrics.columnconfigure(1, weight=1)
        ttk.Label(metrics, textvariable=self.seq_var).grid(row=0, column=0, sticky="w")
        ttk.Label(metrics, textvariable=self.metrics_var).grid(row=0, column=1, sticky="w", padx=(10, 0))
        ttk.Label(metrics, text="Applied:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(
            metrics,
            textvariable=tk.StringVar(),
        )
        self.applied_text = tk.StringVar(value="W0 D0 T0 G0 KD0 S0 MASK 0x000")
        ttk.Label(metrics, textvariable=self.applied_text).grid(row=1, column=1, sticky="w", pady=(6, 0))

        log_frame = ttk.LabelFrame(root, text="Log", padding=10)
        log_frame.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=(8, 0))
        root.rowconfigure(3, weight=1)
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=10, wrap="word")
        self.log.grid(row=0, column=0, sticky="nsew")
        self.log.configure(state="disabled")

    def _add_slider(self, parent: ttk.LabelFrame, row: int, title: str, var: tk.IntVar, lo: int, hi: int) -> ttk.Label:
        ttk.Label(parent, text=title).grid(row=row * 2, column=0, sticky="w", pady=(4, 0))
        value_label = ttk.Label(parent, text="--")
        value_label.grid(row=row * 2, column=1, sticky="e", pady=(4, 0))
        ttk.Scale(parent, from_=lo, to=hi, variable=var, command=self.on_control_changed).grid(
            row=row * 2 + 1, column=0, columnspan=2, sticky="we"
        )
        return value_label

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{time.strftime('%H:%M:%S')} {text}\n")
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _sync_param_labels(self) -> None:
        self.wet_label.configure(text=str(self.wet_var.get()))
        self.decay_label.configure(text=str(self.decay_var.get()))
        self.tail_label.configure(text=str(self.tail_var.get()))
        self.gain_label.configure(text=str(self.gain_var.get()))

    def _mask_from_ui(self) -> int:
        mask = 0
        for key, _text, bit in FX_ITEMS:
            if int(self.switch_vars[key].get()) != 0:
                mask |= (1 << bit)
        return mask & FX_ALL_MASK

    def _sync_fx_summary(self) -> None:
        mask = self._mask_from_ui()
        enabled = sum(1 for _k, _t, b in FX_ITEMS if ((mask >> b) & 1) != 0)
        self.fx_info_var.set(f"FX mask {mask:#05x} | enabled {enabled}/{len(FX_ITEMS)}")

    def _schedule_apply(self) -> None:
        if self.is_flashing_defaults:
            return
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
        self.apply_job = self.root.after(60, self.apply_values)

    def on_control_changed(self, _evt=None) -> None:
        self._sync_param_labels()
        self._sync_fx_summary()
        self._schedule_apply()

    def set_mask(self, mask: int) -> None:
        mask &= FX_ALL_MASK
        for key, _text, bit in FX_ITEMS:
            self.switch_vars[key].set(1 if ((mask >> bit) & 1) else 0)
        self.on_control_changed()

    def set_param_profile(self, wet: int, decay: int, tail: int, gain: int, killdry: int, safety: int) -> None:
        self.wet_var.set(clamp(wet, 0, MAX_WET_DECAY))
        self.decay_var.set(clamp(decay, 0, MAX_WET_DECAY))
        self.tail_var.set(clamp(tail, 0, MAX_TAIL))
        self.gain_var.set(clamp(gain, MIN_GAIN, MAX_GAIN))
        self.killdry_var.set(1 if killdry else 0)
        self.safety_var.set(1 if safety else 0)
        self.on_control_changed()

    def set_default_profile(self) -> None:
        self.set_param_profile(100, 0, 1200, 170, 1, 0)
        self.set_mask(FX_DEFAULT_MASK)
        self.append_log("Loaded default profile")

    def pick_elf(self) -> None:
        p = filedialog.askopenfilename(title="Select firmware.elf", filetypes=[("ELF", "*.elf"), ("All files", "*.*")])
        if p:
            self.elf_var.set(p)
            self.append_log(f"ELF: {p}")

    def _read16(self, key: str) -> int:
        assert self.target is not None and self.syms is not None
        return self.target.read16(self.syms[key]) & 0xFFFF

    def _read32(self, key: str) -> int:
        assert self.target is not None and self.syms is not None
        return self.target.read32(self.syms[key]) & 0xFFFFFFFF

    def _write16(self, key: str, value: int) -> None:
        assert self.target is not None and self.syms is not None
        self.target.write16(self.syms[key], value & 0xFFFF)

    def _write32(self, key: str, value: int) -> None:
        assert self.target is not None and self.syms is not None
        self.target.write32(self.syms[key], value & 0xFFFFFFFF)

    def connect(self) -> None:
        if ConnectHelper is None:
            messagebox.showerror("Missing dependency", "pyocd not available. Please install pyocd.")
            return
        try:
            elf_path = Path(self.elf_var.get()).resolve()
            if not elf_path.exists():
                raise RuntimeError(f"ELF not found: {elf_path}")
            self.syms = load_symbols(elf_path)

            self.session = ConnectHelper.session_with_chosen_probe(
                unique_id=self.probe_var.get().strip(),
                target_override=self.target_name_var.get().strip(),
                blocking=False,
            )
            if self.session is None:
                raise RuntimeError("No debug probe found")
            self.session.open()
            self.target = self.session.target
            self.target.resume()

            self.status_var.set("Connected")
            self.append_log("Connected to target")
            self.pull_from_board()
            self.poll_loop()
        except Exception as e:
            self.append_log(f"Connect failed: {e}")
            self.status_var.set("Connect failed")
            self.disconnect()
            messagebox.showerror("Connect failed", str(e))

    def disconnect(self) -> None:
        if self.poll_job is not None:
            self.root.after_cancel(self.poll_job)
            self.poll_job = None
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
            self.apply_job = None
        try:
            if self.session is not None:
                self.session.close()
        except Exception:
            pass
        self.target = None
        self.session = None
        self.syms = None
        if not self.is_flashing_defaults:
            self.status_var.set("Disconnected")

    def _snapshot_controls(self) -> dict[str, int]:
        return {
            "wet": clamp(int(self.wet_var.get()), 0, MAX_WET_DECAY),
            "decay": clamp(int(self.decay_var.get()), 0, MAX_WET_DECAY),
            "tail": clamp(int(self.tail_var.get()), 0, MAX_TAIL),
            "gain": clamp(int(self.gain_var.get()), MIN_GAIN, MAX_GAIN),
            "killdry": clamp(int(self.killdry_var.get()), 0, MAX_BOOL),
            "safety": clamp(int(self.safety_var.get()), 0, MAX_BOOL),
            "fx_mask": self._mask_from_ui(),
        }

    def _write_controls(self) -> None:
        if self.target is None or self.syms is None:
            return
        snap = self._snapshot_controls()
        self._write16("wet_target", snap["wet"])
        self._write16("decay_target", snap["decay"])
        self._write16("gain_target", snap["gain"])
        self._write16("tail_target", snap["tail"])
        self._write16("killdry_target", snap["killdry"])
        self._write16("safety_target", snap["safety"])
        self._write32("fx_mask_target", snap["fx_mask"])
        seq = self._read32("seq")
        self._write32("seq", (seq + 1) & 0xFFFFFFFF)

    def apply_values(self) -> None:
        self.apply_job = None
        if self.target is None or self.syms is None or self.is_flashing_defaults:
            return
        try:
            self._write_controls()
            self.read_live_state()
        except Exception as e:
            self.append_log(f"Write failed: {e}")
            self.status_var.set("Write error")

    def pull_from_board(self) -> None:
        if self.target is None or self.syms is None:
            return
        try:
            wet = self._read16("wet_applied")
            decay = self._read16("decay_applied")
            gain = self._read16("gain_applied")
            tail = self._read16("tail_applied")
            killdry = self._read16("killdry_applied")
            safety = self._read16("safety_applied")
            fx_mask = self._read32("fx_mask_applied")

            self.wet_var.set(wet)
            self.decay_var.set(decay)
            self.gain_var.set(gain)
            self.tail_var.set(tail)
            self.killdry_var.set(killdry)
            self.safety_var.set(safety)
            self.set_mask(fx_mask)
            self._sync_param_labels()
            self.append_log("Pulled parameters from board")
            self.read_live_state()
        except Exception as e:
            self.append_log(f"Pull failed: {e}")

    def read_live_state(self) -> None:
        if self.target is None or self.syms is None:
            return
        try:
            wet = self._read16("wet_applied")
            decay = self._read16("decay_applied")
            gain = self._read16("gain_applied")
            tail = self._read16("tail_applied")
            killdry = self._read16("killdry_applied")
            safety = self._read16("safety_applied")
            fx_mask = self._read32("fx_mask_applied")
            ack = self._read32("ack")
            seq = self._read32("seq")

            ur = self._read32("underruns")
            ov = self._read32("overruns")
            sat = self._read32("sat")
            ppm = to_s32(self._read32("ppm"))
            ring = self._read32("ring")
            pkts = self._read32("usb_pkts")

            self.applied_wet_var.set(wet)
            self.applied_decay_var.set(decay)
            self.applied_tail_var.set(tail)
            self.applied_gain_var.set(gain)
            self.applied_killdry_var.set(killdry)
            self.applied_safety_var.set(safety)
            self.applied_fx_mask_var.set(f"{fx_mask:#05x}")

            self.seq_var.set(f"ACK/SEQ {ack}/{seq}")
            self.metrics_var.set(f"UR {ur} | OV {ov} | SAT {sat} | PPM {ppm} | RING {ring} | PKT {pkts}")
            self.applied_text.set(f"W{wet} D{decay} T{tail} G{gain} KD{killdry} S{safety} MASK {fx_mask:#05x}")
            self.status_var.set("Running")
        except Exception as e:
            self.append_log(f"Read failed: {e}")
            self.status_var.set("Read error")

    def poll_loop(self) -> None:
        if self.target is None:
            return
        try:
            if str(self.target.get_state()) != "State.RUNNING":
                self.target.resume()
            self.read_live_state()
        except Exception as e:
            self.append_log(f"Poll error: {e}")
            self.status_var.set("Connection lost")
            self.disconnect()
            return
        self.poll_job = self.root.after(220, self.poll_loop)

    def flash_current_as_default(self) -> None:
        if self.is_flashing_defaults:
            return
        snap = self._snapshot_controls()
        confirm = messagebox.askyesno(
            "Confirm",
            "Write current parameters as firmware defaults and flash `usb_audio` now?\n\n"
            f"wet={snap['wet']} decay={snap['decay']} tail={snap['tail']} gain={snap['gain']} "
            f"killdry={snap['killdry']} safety={snap['safety']} fx_mask=0x{snap['fx_mask']:03X}",
        )
        if not confirm:
            return

        self.is_flashing_defaults = True
        try:
            self.status_var.set("Flashing defaults...")
            self.append_log("Writing default override header")
            write_default_override_header(
                DEFAULT_OVERRIDE_HEADER,
                wet=snap["wet"],
                decay=snap["decay"],
                gain=snap["gain"],
                tail=snap["tail"],
                killdry=snap["killdry"],
                safety=snap["safety"],
                fx_mask=snap["fx_mask"],
            )
            self.append_log(f"Updated {DEFAULT_OVERRIDE_HEADER}")

            self.disconnect()
            self.append_log("Building and uploading usb_audio...")
            res = run_pio_upload_usb_audio(PROJECT_ROOT)

            out_lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
            err_lines = [ln for ln in (res.stderr or "").splitlines() if ln.strip()]
            for ln in out_lines[-25:]:
                self.append_log(ln)
            for ln in err_lines[-10:]:
                self.append_log(f"[stderr] {ln}")

            if res.returncode != 0:
                self.status_var.set("Flash failed")
                messagebox.showerror("Flash failed", "Build/upload failed. See log for details.")
                return

            self.status_var.set("Defaults flashed")
            self.elf_var.set(str(find_default_elf()))
            self.append_log("Flash success, reconnecting...")
            self.connect()
            messagebox.showinfo("Done", "Current parameters are saved as firmware defaults and flashed.")
        except Exception as e:
            self.append_log(f"Set default + flash failed: {e}")
            self.status_var.set("Flash failed")
            messagebox.showerror("Failed", str(e))
        finally:
            self.is_flashing_defaults = False

    def on_close(self) -> None:
        self.disconnect()
        self.root.destroy()


def main() -> None:
    ap = argparse.ArgumentParser(description="STM32 Reverb SWD realtime control GUI")
    ap.add_argument("--probe", type=str, default="LU_2022_8888")
    ap.add_argument("--target", type=str, default="stm32f411ceux")
    ap.add_argument("--elf", type=Path, default=find_default_elf())
    args = ap.parse_args()

    root = tk.Tk()
    App(root, probe=args.probe, target=args.target, elf=args.elf)
    root.mainloop()


if __name__ == "__main__":
    main()
