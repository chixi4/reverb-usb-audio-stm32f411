#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    from pyocd.core.helpers import ConnectHelper
except Exception:
    ConnectHelper = None

MAX_WET = 1200
MAX_GAIN = 400
MIN_GAIN = 40
MAX_BOOL = 1
MAX_LOG_LINES = 300
MAX_DIFF_GAIN = 1000
DIFF_STAGES = 8

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent

REQ_SYMBOLS = {
    "wet_target": "g_reverb_wet_target",
    "decay_target": "g_reverb_decay_target",
    "gain_target": "g_reverb_gain_target",
    "tail_target": "g_reverb_tail_target",
    "killdry_target": "g_reverb_killdry_target",
    "safety_target": "g_reverb_safety_target",
    "fx_mask_target": "g_reverb_fx_mask_target",
    "wet_applied": "g_reverb_wet_applied",
    "gain_applied": "g_reverb_gain_applied",
    "killdry_applied": "g_reverb_killdry_applied",
    "key_gate_target": "g_reverb_key_gate_target",
    "key_gate_applied": "g_reverb_key_gate_applied",
    "diff0_target": "g_reverb_diff_gain_target",
    "diff0_applied": "g_reverb_diff_gain_applied",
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


def find_platformio_exe() -> str:
    home = Path.home()
    candidate = home / ".platformio" / "penv" / "Scripts" / "platformio.exe"
    if candidate.exists():
        return str(candidate)
    return "platformio"


def set_reverb_num_diff(source_path: Path, diff_count: int) -> None:
    if diff_count not in (4, 6, 7, 8):
        raise ValueError("diff_count must be one of 4, 6, 7, 8")
    text = source_path.read_text(encoding="utf-8")
    new_text, changed = re.subn(r"#define RVB_NUM_DIFF\s+\d+U", f"#define RVB_NUM_DIFF {diff_count}U", text, count=1)
    if changed != 1:
        raise RuntimeError("Cannot locate RVB_NUM_DIFF in source")
    source_path.write_text(new_text, encoding="utf-8")


def update_default_header(
    header_path: Path,
    wet: int,
    gain: int,
    killdry: int,
    diff_gains: list[int],
) -> None:
    if len(diff_gains) != DIFF_STAGES:
        raise RuntimeError("diff_gains must have 8 values")
    text = header_path.read_text(encoding="utf-8")
    replacements = [
        (r"#define REVERB_DEFAULT_WET\s+\d+U", f"#define REVERB_DEFAULT_WET {wet}U"),
        (r"#define REVERB_DEFAULT_GAIN\s+\d+U", f"#define REVERB_DEFAULT_GAIN {gain}U"),
        (r"#define REVERB_DEFAULT_KILLDRY\s+\d+U", f"#define REVERB_DEFAULT_KILLDRY {killdry}U"),
        (r"#define REVERB_DEFAULT_DECAY\s+\d+U", "#define REVERB_DEFAULT_DECAY 0U"),
        (r"#define REVERB_DEFAULT_TAIL\s+\d+U", "#define REVERB_DEFAULT_TAIL 0U"),
        (r"#define REVERB_DEFAULT_SAFETY\s+\d+U", "#define REVERB_DEFAULT_SAFETY 0U"),
        (r"#define REVERB_FX_DEFAULT_MASK\s+0x[0-9A-Fa-f]+UL", "#define REVERB_FX_DEFAULT_MASK 0xCUL"),
    ]
    for i in range(DIFF_STAGES):
        replacements.append(
            (
                rf"#define REVERB_DEFAULT_DIFF_GAIN{i}\s+\d+U",
                f"#define REVERB_DEFAULT_DIFF_GAIN{i} {int(diff_gains[i])}U",
            )
        )
    for pattern, repl in replacements:
        text, changed = re.subn(pattern, repl, text, count=1)
        if changed != 1:
            raise RuntimeError(f"Cannot update {pattern} in {header_path}")
    header_path.write_text(text, encoding="utf-8")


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


def to_s32(v: int) -> int:
    v &= 0xFFFFFFFF
    if v & 0x80000000:
        return v - 0x100000000
    return v


def clamp(v: int, lo: int, hi: int) -> int:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


class App:
    def __init__(self, root: tk.Tk, probe: str, target: str, elf: Path):
        self.root = root
        self.session = None
        self.target = None
        self.syms: dict[str, int] | None = None
        self.apply_job = None
        self.poll_job = None
        self.variant_buttons: list[ttk.Button] = []
        self.flash_params_button: ttk.Button | None = None
        self.param_labels: dict[str, ttk.Label] = {}
        self.diff_vars: list[tk.IntVar] = []
        self.diff_labels: list[ttk.Label] = []

        self.root.title("STM32 Reverb Minimal Control")
        self.root.geometry("1120x820")
        self.root.minsize(980, 700)

        self.probe_var = tk.StringVar(value=probe)
        self.target_name_var = tk.StringVar(value=target)
        self.elf_var = tk.StringVar(value=str(elf))

        self.status_var = tk.StringVar(value="Disconnected")
        self.seq_var = tk.StringVar(value="ACK/SEQ --/--")
        self.metrics_var = tk.StringVar(value="UR -- | OV -- | SAT -- | PPM -- | RING -- | PKT --")
        self.applied_var = tk.StringVar(value="APPLIED W-- G-- K-- KEY -- D0..D7 --")

        self.wet_var = tk.IntVar(value=1200)
        self.gain_var = tk.IntVar(value=170)
        self.killdry_var = tk.IntVar(value=0)
        for i in range(DIFF_STAGES):
            self.diff_vars.append(tk.IntVar(value=300 + (DIFF_STAGES - 1 - i) * 50))

        self._build_ui()
        self._sync_labels()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self.root, padding=12)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=3)
        root.columnconfigure(1, weight=4)
        root.rowconfigure(2, weight=1)
        root.rowconfigure(3, weight=1)

        title = ttk.Frame(root)
        title.grid(row=0, column=0, columnspan=2, sticky="we", pady=(0, 8))
        title.columnconfigure(0, weight=1)
        ttk.Label(title, text="STM32 Reverb Minimal Control", font=("Segoe UI", 14, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(title, textvariable=self.status_var).grid(row=0, column=1, sticky="e")

        left = ttk.LabelFrame(root, text="Connection and Flash", padding=10)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(1, weight=1)

        ttk.Label(left, text="Probe").grid(row=0, column=0, sticky="w")
        ttk.Entry(left, textvariable=self.probe_var).grid(row=0, column=1, sticky="we", padx=(6, 0))
        ttk.Label(left, text="Target").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(left, textvariable=self.target_name_var).grid(row=1, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Label(left, text="ELF").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(left, textvariable=self.elf_var).grid(row=2, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Button(left, text="Browse", command=self.pick_elf).grid(row=3, column=1, sticky="e", pady=(6, 0))

        row_btn = ttk.Frame(left)
        row_btn.grid(row=4, column=0, columnspan=2, sticky="we", pady=(10, 0))
        ttk.Button(row_btn, text="Connect", command=self.connect).pack(side="left")
        ttk.Button(row_btn, text="Disconnect", command=self.disconnect).pack(side="left", padx=(6, 0))
        ttk.Button(row_btn, text="Pull", command=self.pull_from_board).pack(side="left", padx=(6, 0))
        ttk.Button(row_btn, text="Apply", command=self.apply_values).pack(side="left", padx=(6, 0))

        ttk.Label(left, text="固定8级算法刷入").grid(row=5, column=0, sticky="w", pady=(10, 0))
        flash = ttk.Frame(left)
        flash.grid(row=6, column=0, columnspan=2, sticky="we", pady=(6, 0))
        button = ttk.Button(flash, text="Flash D8", command=lambda: self.flash_diff_variant(8))
        button.pack(side="left", padx=(0, 6))
        self.variant_buttons.append(button)

        self.flash_params_button = ttk.Button(
            left,
            text="Flash Current Minimal Params",
            command=self.flash_current_params_as_default,
        )
        self.flash_params_button.grid(row=7, column=0, columnspan=2, sticky="we", pady=(10, 0))

        right = ttk.LabelFrame(root, text="Realtime Parameter Panel", padding=10)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.columnconfigure(1, weight=1)

        params = ttk.LabelFrame(right, text="Main Params", padding=8)
        params.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        params.columnconfigure(1, weight=1)

        self._add_slider(params, 0, "Wet", self.wet_var, 0, MAX_WET)
        self._add_slider(params, 1, "Gain", self.gain_var, MIN_GAIN, MAX_GAIN)
        self._add_slider(params, 2, "KillDry", self.killdry_var, 0, MAX_BOOL)

        diff = ttk.LabelFrame(right, text="8 Stage Diffuser", padding=8)
        diff.grid(row=0, column=1, sticky="nsew")
        diff.columnconfigure(1, weight=1)
        for i in range(DIFF_STAGES):
            ttk.Label(diff, text=f"D{i+1}").grid(row=i * 2, column=0, sticky="w", pady=(2, 0))
            lbl = ttk.Label(diff, text="--")
            lbl.grid(row=i * 2, column=1, sticky="e", pady=(2, 0))
            ttk.Scale(diff, from_=0, to=MAX_DIFF_GAIN, variable=self.diff_vars[i], command=self.on_control_changed).grid(
                row=i * 2 + 1, column=0, columnspan=2, sticky="we"
            )
            self.diff_labels.append(lbl)

        live = ttk.LabelFrame(root, text="Live Status", padding=10)
        live.grid(row=2, column=0, columnspan=2, sticky="we", pady=(8, 0))
        live.columnconfigure(1, weight=1)
        ttk.Label(live, textvariable=self.seq_var).grid(row=0, column=0, sticky="w")
        ttk.Label(live, textvariable=self.metrics_var).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(live, textvariable=self.applied_var).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        log_frame = ttk.LabelFrame(root, text="Log", padding=10)
        log_frame.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log = tk.Text(log_frame, height=10, wrap="word")
        self.log.grid(row=0, column=0, sticky="nsew")
        self.log.configure(state="disabled")

    def _add_slider(self, parent: ttk.LabelFrame, row: int, title: str, var: tk.IntVar, lo: int, hi: int) -> None:
        ttk.Label(parent, text=title).grid(row=row * 2, column=0, sticky="w", pady=(4, 0))
        value_label = ttk.Label(parent, text="--")
        value_label.grid(row=row * 2, column=1, sticky="e", pady=(4, 0))
        ttk.Scale(parent, from_=lo, to=hi, variable=var, command=self.on_control_changed).grid(
            row=row * 2 + 1, column=0, columnspan=2, sticky="we"
        )
        self.param_labels[title.lower()] = value_label

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{time.strftime('%H:%M:%S')} {text}\n")
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _sync_labels(self) -> None:
        self.param_labels["wet"].configure(text=str(self.wet_var.get()))
        self.param_labels["gain"].configure(text=str(self.gain_var.get()))
        self.param_labels["killdry"].configure(text=str(self.killdry_var.get()))
        for i in range(DIFF_STAGES):
            self.diff_labels[i].configure(text=str(self.diff_vars[i].get()))

    def on_control_changed(self, _evt=None) -> None:
        self._sync_labels()
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
        self.apply_job = self.root.after(60, self.apply_values)

    def _read16(self, key: str) -> int:
        assert self.target is not None and self.syms is not None
        return self.target.read16(self.syms[key]) & 0xFFFF

    def _read32(self, key: str) -> int:
        assert self.target is not None and self.syms is not None
        return self.target.read32(self.syms[key]) & 0xFFFFFFFF

    def _write16(self, key: str, value: int) -> None:
        assert self.target is not None and self.syms is not None
        self.target.write16(self.syms[key], value & 0xFFFF)

    def _write8(self, key: str, value: int) -> None:
        assert self.target is not None and self.syms is not None
        self.target.write8(self.syms[key], value & 0xFF)

    def _read8(self, key: str) -> int:
        assert self.target is not None and self.syms is not None
        return self.target.read8(self.syms[key]) & 0xFF

    def _write32(self, key: str, value: int) -> None:
        assert self.target is not None and self.syms is not None
        self.target.write32(self.syms[key], value & 0xFFFFFFFF)

    def _set_flash_buttons_state(self, enabled: bool) -> None:
        state = tk.NORMAL if enabled else tk.DISABLED
        for button in self.variant_buttons:
            button.configure(state=state)
        if self.flash_params_button is not None:
            self.flash_params_button.configure(state=state)

    def _run_cmd(self, cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        self.append_log("$ " + " ".join(cmd))
        completed = subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True)
        out_lines = [line for line in completed.stdout.splitlines() if line.strip()]
        err_lines = [line for line in completed.stderr.splitlines() if line.strip()]
        for line in out_lines[-6:]:
            self.append_log(line)
        for line in err_lines[-6:]:
            self.append_log(line)
        if completed.returncode != 0:
            tail = (out_lines + err_lines)[-10:]
            detail = "\n".join(tail)
            if detail:
                raise RuntimeError(f"Command failed ({completed.returncode}): {' '.join(cmd)}\n{detail}")
            raise RuntimeError(f"Command failed ({completed.returncode}): {' '.join(cmd)}")
        return completed

    def _flash_bin_with_retry(self, firmware_bin: Path) -> None:
        cmd = [
            sys.executable,
            "-m",
            "pyocd",
            "flash",
            "-u",
            self.probe_var.get().strip(),
            "-t",
            self.target_name_var.get().strip(),
            str(firmware_bin),
        ]
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                self._run_cmd(cmd, PROJECT_ROOT)
                return
            except Exception as e:
                last_error = e
                msg = str(e).lower()
                if ("already open" in msg) or ("busy" in msg):
                    self.append_log(f"Probe busy, retry {attempt}/3")
                    time.sleep(0.8)
                    continue
                raise
        if last_error is not None:
            raise last_error
        raise RuntimeError("Flash failed")

    def _wait_for_ack(self, timeout_ms: int = 300) -> None:
        if self.target is None or self.syms is None:
            return
        t0 = time.time()
        while True:
            seq = self._read32("seq")
            ack = self._read32("ack")
            if seq == ack:
                return
            if (time.time() - t0) * 1000.0 >= float(timeout_ms):
                return
            time.sleep(0.01)

    def _build_and_flash(self) -> None:
        pio = find_platformio_exe()
        self._run_cmd([pio, "run", "-e", "usb_audio"], PROJECT_ROOT)

        firmware_bin = PROJECT_ROOT / ".pio" / "build" / "usb_audio" / "firmware.bin"
        if not firmware_bin.exists():
            raise RuntimeError(f"Firmware not found: {firmware_bin}")

        self._flash_bin_with_retry(firmware_bin)
        self.elf_var.set(str(find_default_elf()))

    def flash_diff_variant(self, diff_count: int) -> None:
        if diff_count != 8:
            raise RuntimeError("Only D8 is supported in minimal mode")
        reconnect = self.session is not None
        self._set_flash_buttons_state(False)
        if reconnect:
            self.disconnect()
            time.sleep(0.25)

        try:
            source_path = PROJECT_ROOT / "src" / "usb_audio" / "reverb_fx.c"
            self.status_var.set(f"Building D{diff_count}")
            self.root.update_idletasks()
            set_reverb_num_diff(source_path, diff_count)
            self.append_log(f"Set diffuser stages to {diff_count}")

            self.status_var.set(f"Flashing D{diff_count}")
            self.root.update_idletasks()
            self._build_and_flash()

            self.status_var.set(f"D{diff_count} flashed")
            self.append_log(f"Flash completed for D{diff_count}")
        except Exception as e:
            self.append_log(f"Flash D{diff_count} failed: {e}")
            self.status_var.set("Flash failed")
            messagebox.showerror("Flash failed", str(e))
        finally:
            if reconnect:
                self.connect()
            self._set_flash_buttons_state(True)

    def flash_current_params_as_default(self) -> None:
        reconnect = self.session is not None
        self._set_flash_buttons_state(False)

        wet = clamp(int(self.wet_var.get()), 0, MAX_WET)
        gain = clamp(int(self.gain_var.get()), MIN_GAIN, MAX_GAIN)
        killdry = clamp(int(self.killdry_var.get()), 0, MAX_BOOL)
        diff_gains = [clamp(int(v.get()), 0, MAX_DIFF_GAIN) for v in self.diff_vars]

        if reconnect:
            self.disconnect()
            time.sleep(0.25)

        try:
            header_path = PROJECT_ROOT / "include" / "reverb_defaults_override.h"
            self.status_var.set("Writing defaults")
            self.root.update_idletasks()
            update_default_header(header_path, wet, gain, killdry, diff_gains)
            self.append_log(f"Defaults set W{wet} G{gain} K{killdry} D={diff_gains}")

            self.status_var.set("Building and flashing")
            self.root.update_idletasks()
            self._build_and_flash()

            self.status_var.set("Defaults flashed")
            self.append_log("Current GUI params flashed as board defaults")
        except Exception as e:
            self.append_log(f"Flash defaults failed: {e}")
            self.status_var.set("Flash failed")
            messagebox.showerror("Flash defaults failed", str(e))
        finally:
            if reconnect:
                self.connect()
            self._set_flash_buttons_state(True)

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
        self.status_var.set("Disconnected")

    def _write_controls(self) -> None:
        if self.target is None or self.syms is None:
            return

        wet = clamp(int(self.wet_var.get()), 0, MAX_WET)
        gain = clamp(int(self.gain_var.get()), MIN_GAIN, MAX_GAIN)
        killdry = clamp(int(self.killdry_var.get()), 0, MAX_BOOL)
        diff_gains = [clamp(int(v.get()), 0, MAX_DIFF_GAIN) for v in self.diff_vars]

        self._write16("wet_target", wet)
        self._write16("gain_target", gain)
        self._write16("killdry_target", killdry)
        self._write16("decay_target", 0)
        self._write16("tail_target", 0)
        self._write16("safety_target", 0)
        self._write32("fx_mask_target", 0x0C)
        for i in range(DIFF_STAGES):
            self.target.write16(self.syms["diff0_target"] + i * 2, diff_gains[i] & 0xFFFF)

        seq = self._read32("seq")
        self._write32("seq", (seq + 1) & 0xFFFFFFFF)

    def apply_values(self) -> None:
        self.apply_job = None
        if self.target is None or self.syms is None:
            return
        try:
            self._write_controls()
            self._wait_for_ack(300)
            self.read_live_state()
        except Exception as e:
            self.append_log(f"Write failed: {e}")
            self.status_var.set("Write error")

    def pull_from_board(self) -> None:
        if self.target is None or self.syms is None:
            return
        try:
            wet = self._read16("wet_applied")
            gain = self._read16("gain_applied")
            killdry = self._read16("killdry_applied")
            key_gate = self._read8("key_gate_applied")
            diff_applied = []
            for i in range(DIFF_STAGES):
                diff_applied.append(self.target.read16(self.syms["diff0_applied"] + i * 2) & 0xFFFF)

            self.wet_var.set(wet)
            self.gain_var.set(gain)
            self.killdry_var.set(killdry)
            for i in range(DIFF_STAGES):
                self.diff_vars[i].set(diff_applied[i])

            self._sync_labels()
            self.applied_var.set(
                f"APPLIED W{wet} G{gain} K{killdry} KEY {'ON' if key_gate else 'OFF'} D0..D7 {diff_applied}"
            )
            self.append_log("Pulled minimal params from board")
            self.read_live_state()
        except Exception as e:
            self.append_log(f"Pull failed: {e}")

    def read_live_state(self) -> None:
        if self.target is None or self.syms is None:
            return
        try:
            ack = self._read32("ack")
            seq = self._read32("seq")
            ur = self._read32("underruns")
            ov = self._read32("overruns")
            sat = self._read32("sat")
            ppm = to_s32(self._read32("ppm"))
            ring = self._read32("ring")
            pkts = self._read32("usb_pkts")

            wet = self._read16("wet_applied")
            gain = self._read16("gain_applied")
            killdry = self._read16("killdry_applied")
            key_gate = self._read8("key_gate_applied")
            diff_applied = []
            for i in range(DIFF_STAGES):
                diff_applied.append(self.target.read16(self.syms["diff0_applied"] + i * 2) & 0xFFFF)

            self.seq_var.set(f"ACK/SEQ {ack}/{seq}")
            self.metrics_var.set(f"UR {ur} | OV {ov} | SAT {sat} | PPM {ppm} | RING {ring} | PKT {pkts}")
            self.applied_var.set(
                f"APPLIED W{wet} G{gain} K{killdry} KEY {'ON' if key_gate else 'OFF'} D0..D7 {diff_applied}"
            )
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

    def pick_elf(self) -> None:
        p = filedialog.askopenfilename(title="Select firmware.elf", filetypes=[("ELF", "*.elf"), ("All files", "*.*")])
        if p:
            self.elf_var.set(p)
            self.append_log(f"ELF: {p}")

    def on_close(self) -> None:
        self.disconnect()
        self.root.destroy()


def main() -> None:
    ap = argparse.ArgumentParser(description="STM32 Reverb realtime minimal control GUI")
    ap.add_argument("--probe", type=str, default="LU_2022_8888")
    ap.add_argument("--target", type=str, default="stm32f411ceux")
    ap.add_argument("--elf", type=Path, default=find_default_elf())
    args = ap.parse_args()

    root = tk.Tk()
    App(root, probe=args.probe, target=args.target, elf=args.elf)
    root.mainloop()


if __name__ == "__main__":
    main()
