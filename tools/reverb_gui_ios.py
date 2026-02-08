#!/usr/bin/env python3
import argparse
import subprocess
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from pyocd.core.helpers import ConnectHelper

MAX_WET_DECAY = 1200
MAX_TAIL = 1200
MIN_GAIN = 40
MAX_GAIN = 400
MAX_BOOL = 1
MAX_LOG_LINES = 500

FX_ITEMS = [
    ("input_dc", "输入DC阻断", 0),
    ("predelay", "前级延时", 1),
    ("early", "早期反射", 2),
    ("diffuser", "扩散器", 3),
    ("modulation", "延时调制", 4),
    ("feedback", "反馈回路", 5),
    ("tone", "色彩滤波", 6),
    ("output_dc", "输出DC阻断", 7),
    ("noise_gate", "静音门限", 8),
    ("adaptive_norm", "自适应归一", 9),
    ("washout", "冲刷增强", 10),
    ("limiter", "限幅保护", 11),
]

FX_ALL_MASK = (1 << len(FX_ITEMS)) - 1
FX_DEFAULT_MASK = (1 << 2) | (1 << 3) | (1 << 6)  # early + diffuser + tone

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
    for cand in sorted((PROJECT_ROOT / ".pio" / "build").glob("*/firmware.elf")):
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
        raise RuntimeError("ELF 缺少符号: " + ", ".join(missing))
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


def _fmt_u16(value: int) -> str:
    return f"{int(value) & 0xFFFF}U"


def _fmt_u32_hex(value: int) -> str:
    return f"0x{(int(value) & 0xFFFFFFFF):X}UL"


def write_default_override_header(
    path: Path,
    *,
    wet: int,
    decay: int,
    gain: int,
    tail: int,
    killdry: int,
    safety: int,
    fx_mask: int,
) -> None:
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

        self.palette = {
            "bg": "#0A0F1C",
            "panel": "#111A2E",
            "panel_alt": "#15233D",
            "text": "#EAF2FF",
            "muted": "#A7B6D2",
            "accent": "#4F8CFF",
            "accent_soft": "#8FB4FF",
            "ok": "#34D399",
            "warn": "#FBBF24",
            "bad": "#F87171",
            "line": "#253656",
            "log_bg": "#091126",
        }

        self.root.title("Reverb Control Studio")
        self.root.geometry("1320x860")
        self.root.minsize(1080, 720)
        self.root.configure(bg=self.palette["bg"])

        self.probe_var = tk.StringVar(value=probe)
        self.target_name_var = tk.StringVar(value=target)
        self.elf_var = tk.StringVar(value=str(elf))

        self.status_var = tk.StringVar(value="未连接")
        self.seq_var = tk.StringVar(value="ACK/SEQ --/--")
        self.metrics_var = tk.StringVar(value="UR -- | OV -- | SAT -- | PPM -- | RING -- | PKT --")
        self.fx_info_var = tk.StringVar(value="模块开关: --")

        self.wet_var = tk.IntVar(value=1200)
        self.decay_var = tk.IntVar(value=0)
        self.tail_var = tk.IntVar(value=1200)
        self.gain_var = tk.IntVar(value=100)
        self.killdry_var = tk.IntVar(value=1)
        self.safety_var = tk.IntVar(value=1)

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

        self.override_header = PROJECT_ROOT / "include" / "reverb_defaults_override.h"
        self.is_flashing_defaults = False

        self._setup_styles()
        self._build_ui()
        self._sync_param_labels()
        self._sync_fx_summary()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")

        style.configure("Root.TFrame", background=self.palette["bg"])
        style.configure("Card.TFrame", background=self.palette["panel"], relief="flat")
        style.configure("CardAlt.TFrame", background=self.palette["panel_alt"], relief="flat")
        style.configure(
            "Title.TLabel",
            background=self.palette["bg"],
            foreground=self.palette["text"],
            font=("Bahnschrift", 26, "bold"),
        )
        style.configure(
            "SubTitle.TLabel",
            background=self.palette["bg"],
            foreground=self.palette["muted"],
            font=("Segoe UI Variable", 11),
        )
        style.configure(
            "CardTitle.TLabel",
            background=self.palette["panel"],
            foreground=self.palette["text"],
            font=("Segoe UI Variable", 12, "bold"),
        )
        style.configure(
            "CardText.TLabel",
            background=self.palette["panel"],
            foreground=self.palette["muted"],
            font=("Segoe UI Variable", 10),
        )
        style.configure(
            "Small.TLabel",
            background=self.palette["panel_alt"],
            foreground=self.palette["muted"],
            font=("Consolas", 10),
        )
        style.configure(
            "Val.TLabel",
            background=self.palette["panel_alt"],
            foreground=self.palette["text"],
            font=("Segoe UI Variable", 14, "bold"),
        )
        style.configure(
            "Primary.TButton",
            background=self.palette["accent"],
            foreground="#FFFFFF",
            borderwidth=0,
            padding=(14, 8),
            font=("Segoe UI Variable", 10, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[("active", self.palette["accent_soft"]), ("pressed", self.palette["accent"])],
        )
        style.configure(
            "Secondary.TButton",
            background=self.palette["panel_alt"],
            foreground=self.palette["text"],
            borderwidth=0,
            padding=(12, 7),
            font=("Segoe UI Variable", 10),
        )
        style.map(
            "Secondary.TButton",
            background=[("active", "#213459"), ("pressed", "#1A2A48")],
        )
        style.configure("TEntry", fieldbackground="#0C1324", foreground=self.palette["text"])
        style.configure("TCheckbutton", background=self.palette["panel"], foreground=self.palette["text"])
        style.map("TCheckbutton", background=[("active", self.palette["panel"])])
        style.configure("TScale", background=self.palette["panel"])
        style.configure(
            "Blue.Horizontal.TProgressbar",
            troughcolor="#0D1527",
            background=self.palette["accent"],
            lightcolor=self.palette["accent_soft"],
            darkcolor=self.palette["accent"],
            bordercolor=self.palette["line"],
        )

    def _build_ui(self) -> None:
        root = ttk.Frame(self.root, style="Root.TFrame", padding=18)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        head = ttk.Frame(root, style="Root.TFrame")
        head.grid(row=0, column=0, sticky="we", pady=(0, 12))
        head.columnconfigure(0, weight=1)
        head.columnconfigure(1, weight=0)
        ttk.Label(head, text="Reverb Control Studio", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            head,
            text="STM32 全参数 + 算法模块开关 | SWD 实时回读",
            style="SubTitle.TLabel",
        ).grid(row=1, column=0, sticky="w")
        self.status_pill = tk.Label(
            head,
            textvariable=self.status_var,
            bg="#2A3D66",
            fg="#FFFFFF",
            padx=12,
            pady=6,
            font=("Segoe UI Variable", 10, "bold"),
        )
        self.status_pill.grid(row=0, column=1, rowspan=2, sticky="e")

        body = ttk.Frame(root, style="Root.TFrame")
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=9)
        body.columnconfigure(1, weight=11)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body, style="Root.TFrame")
        right = ttk.Frame(body, style="Root.TFrame")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right.grid(row=0, column=1, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(2, weight=1)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        right.rowconfigure(2, weight=1)

        self._build_connection_card(left).grid(row=0, column=0, sticky="we")
        self._build_param_card(left).grid(row=1, column=0, sticky="we", pady=(10, 10))
        self._build_metrics_card(left).grid(row=2, column=0, sticky="nsew")
        self._build_switch_card(right).grid(row=0, column=0, sticky="nsew")
        self._build_log_card(right).grid(row=1, column=0, rowspan=2, sticky="nsew", pady=(10, 0))

    def _build_connection_card(self, parent: ttk.Frame) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=14)
        card.columnconfigure(1, weight=1)
        card.columnconfigure(3, weight=1)

        ttk.Label(card, text="连接", style="CardTitle.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(card, text="Probe ID", style="CardText.TLabel").grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(card, textvariable=self.probe_var).grid(row=1, column=1, sticky="we", pady=(10, 0), padx=(8, 12))
        ttk.Label(card, text="Target", style="CardText.TLabel").grid(row=1, column=2, sticky="w", pady=(10, 0))
        ttk.Entry(card, textvariable=self.target_name_var).grid(row=1, column=3, sticky="we", pady=(10, 0), padx=(8, 0))

        ttk.Label(card, text="ELF", style="CardText.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(card, textvariable=self.elf_var).grid(row=2, column=1, columnspan=2, sticky="we", pady=(8, 0), padx=(8, 8))
        ttk.Button(card, text="浏览", style="Secondary.TButton", command=self.pick_elf).grid(
            row=2, column=3, sticky="e", pady=(8, 0)
        )

        btns = ttk.Frame(card, style="Card.TFrame")
        btns.grid(row=3, column=0, columnspan=4, sticky="we", pady=(12, 0))
        ttk.Button(btns, text="连接", style="Primary.TButton", command=self.connect).pack(side="left")
        ttk.Button(btns, text="断开", style="Secondary.TButton", command=self.disconnect).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="读取当前", style="Secondary.TButton", command=self.pull_from_board).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="默认参数", style="Secondary.TButton", command=self.set_default_profile).pack(
            side="right"
        )
        return card

    def _add_slider_row(
        self,
        parent: ttk.Frame,
        row: int,
        title: str,
        var: tk.IntVar,
        lo: int,
        hi: int,
    ) -> ttk.Label:
        ttk.Label(parent, text=title, style="CardText.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 0))
        val = ttk.Label(parent, text="--", style="CardText.TLabel")
        val.grid(row=row, column=2, sticky="e", pady=(8, 0))
        ttk.Scale(parent, from_=lo, to=hi, variable=var, command=self.on_control_changed).grid(
            row=row + 1, column=0, columnspan=3, sticky="we"
        )
        return val

    def _build_param_card(self, parent: ttk.Frame) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=14)
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)
        card.columnconfigure(2, weight=0)

        ttk.Label(card, text="参数", style="CardTitle.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        self.wet_label = self._add_slider_row(card, 1, "湿声", self.wet_var, 0, MAX_WET_DECAY)
        self.decay_label = self._add_slider_row(card, 3, "衰减", self.decay_var, 0, MAX_WET_DECAY)
        self.tail_label = self._add_slider_row(card, 5, "持续时间", self.tail_var, 0, MAX_TAIL)
        self.gain_label = self._add_slider_row(card, 7, "增益(%)", self.gain_var, MIN_GAIN, MAX_GAIN)

        opts = ttk.Frame(card, style="Card.TFrame")
        opts.grid(row=9, column=0, columnspan=3, sticky="we", pady=(10, 0))
        ttk.Checkbutton(opts, text="Kill Dry", variable=self.killdry_var, command=self.on_control_changed).pack(side="left")
        ttk.Checkbutton(opts, text="Safety", variable=self.safety_var, command=self.on_control_changed).pack(
            side="left", padx=(14, 0)
        )

        preset = ttk.Frame(card, style="Card.TFrame")
        preset.grid(row=10, column=0, columnspan=3, sticky="we", pady=(10, 0))
        ttk.Button(
            preset,
            text="现代大厅",
            style="Secondary.TButton",
            command=lambda: self.set_param_profile(130, 145, 160, 150, 0, 1),
        ).pack(side="left")
        ttk.Button(
            preset,
            text="超长尾音",
            style="Secondary.TButton",
            command=lambda: self.set_param_profile(160, 170, 220, 180, 1, 1),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            preset,
            text="极限冲刷",
            style="Secondary.TButton",
            command=lambda: self.set_param_profile(1150, 1100, 1200, 170, 1, 1),
        ).pack(side="left", padx=(8, 0))
        return card

    def _build_switch_card(self, parent: ttk.Frame) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=14)
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="算法模块开关", style="CardTitle.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(card, textvariable=self.fx_info_var, style="CardText.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 6)
        )

        for idx, (key, text, _bit) in enumerate(FX_ITEMS):
            r = 2 + (idx // 2)
            c = idx % 2
            ttk.Checkbutton(
                card,
                text=text,
                variable=self.switch_vars[key],
                command=self.on_control_changed,
            ).grid(row=r, column=c, sticky="w", padx=(0, 8), pady=(2, 0))

        ctrl = ttk.Frame(card, style="Card.TFrame")
        ctrl.grid(row=2 + ((len(FX_ITEMS) + 1) // 2), column=0, columnspan=2, sticky="we", pady=(10, 0))
        ttk.Button(ctrl, text="全部开启", style="Secondary.TButton", command=lambda: self.set_mask(FX_ALL_MASK)).pack(
            side="left"
        )
        ttk.Button(ctrl, text="全部关闭", style="Secondary.TButton", command=lambda: self.set_mask(0)).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(
            ctrl,
            text="默认(早反/扩散/色彩)",
            style="Secondary.TButton",
            command=lambda: self.set_mask(FX_DEFAULT_MASK),
        ).pack(side="left", padx=(8, 0))
        return card

    def _build_metrics_card(self, parent: ttk.Frame) -> ttk.Frame:
        card = ttk.Frame(parent, style="CardAlt.TFrame", padding=14)
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="实时状态", style="Val.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(card, textvariable=self.seq_var, style="Small.TLabel").grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Label(card, textvariable=self.metrics_var, style="Small.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 8)
        )

        self._metric_row(card, 3, "湿声", self.applied_wet_var, MAX_WET_DECAY)
        self._metric_row(card, 4, "衰减", self.applied_decay_var, MAX_WET_DECAY)
        self._metric_row(card, 5, "尾长", self.applied_tail_var, MAX_TAIL)
        self._metric_row(card, 6, "增益", self.applied_gain_var, MAX_GAIN)
        ttk.Label(card, text="已应用 KillDry", style="Small.TLabel").grid(row=7, column=0, sticky="w", pady=(8, 0))
        ttk.Label(card, textvariable=self.applied_killdry_var, style="Small.TLabel").grid(row=7, column=1, sticky="w")
        ttk.Label(card, text="已应用 Safety", style="Small.TLabel").grid(row=8, column=0, sticky="w")
        ttk.Label(card, textvariable=self.applied_safety_var, style="Small.TLabel").grid(row=8, column=1, sticky="w")
        ttk.Label(card, text="FX Mask", style="Small.TLabel").grid(row=9, column=0, sticky="w")
        ttk.Label(card, textvariable=self.applied_fx_mask_var, style="Small.TLabel").grid(row=9, column=1, sticky="w")
        return card

    def _metric_row(self, parent: ttk.Frame, row: int, label: str, var: tk.IntVar, maxv: int) -> None:
        ttk.Label(parent, text=label, style="Small.TLabel").grid(row=row, column=0, sticky="w", pady=(6, 0))
        ttk.Progressbar(
            parent,
            variable=var,
            maximum=maxv,
            style="Blue.Horizontal.TProgressbar",
        ).grid(row=row, column=1, sticky="we", padx=(8, 8), pady=(6, 0))
        ttk.Label(parent, textvariable=var, style="Small.TLabel").grid(row=row, column=2, sticky="e", pady=(6, 0))

    def _build_log_card(self, parent: ttk.Frame) -> ttk.Frame:
        card = ttk.Frame(parent, style="CardAlt.TFrame", padding=14)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        ttk.Label(card, text="日志", style="Val.TLabel").grid(row=0, column=0, sticky="w")
        self.log = tk.Text(
            card,
            height=20,
            bg=self.palette["log_bg"],
            fg="#D5E2FF",
            insertbackground="#A8C5FF",
            relief="flat",
            font=("Consolas", 10),
            padx=10,
            pady=8,
            wrap="word",
        )
        self.log.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        self.log.configure(state="disabled")
        return card

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{time.strftime('%H:%M:%S')} {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def set_status(self, text: str, level: str = "warn") -> None:
        self.status_var.set(text)
        color = self.palette["warn"]
        if level == "ok":
            color = self.palette["ok"]
        elif level == "bad":
            color = self.palette["bad"]
        self.status_pill.configure(bg=color)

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
        on_count = 0
        for _key, _text, bit in FX_ITEMS:
            if (mask >> bit) & 1:
                on_count += 1
        self.fx_info_var.set(f"当前掩码 {mask:#05x} | 启用模块 {on_count}/{len(FX_ITEMS)}")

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
        self.set_param_profile(1200, 0, 1200, 100, 1, 1)
        self.set_mask(FX_DEFAULT_MASK)
        self.append_log("已载入默认参数 + 默认模块开关")

    def pick_elf(self) -> None:
        p = filedialog.askopenfilename(
            title="选择 firmware.elf",
            filetypes=[("ELF", "*.elf"), ("All files", "*.*")],
        )
        if p:
            self.elf_var.set(p)
            self.append_log(f"ELF: {p}")

    def _schedule_apply(self) -> None:
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
        self.apply_job = self.root.after(60, self.apply_values)

    def on_control_changed(self, _evt=None) -> None:
        self._sync_param_labels()
        self._sync_fx_summary()
        self._schedule_apply()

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
                raise RuntimeError("未找到调试探针")
            self.session.open()
            self.target = self.session.target
            self.target.resume()

            self.set_status("已连接", "ok")
            self.append_log("目标连接成功")
            self.pull_from_board()
            self.poll_loop()
        except Exception as e:
            self.append_log(f"连接失败: {e}")
            self.set_status("连接失败", "bad")
            self.disconnect()
            messagebox.showerror("连接失败", str(e))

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
        self.set_status("未连接", "bad")

    def _write_controls(self) -> None:
        if self.target is None or self.syms is None:
            return
        wet = clamp(int(self.wet_var.get()), 0, MAX_WET_DECAY)
        decay = clamp(int(self.decay_var.get()), 0, MAX_WET_DECAY)
        tail = clamp(int(self.tail_var.get()), 0, MAX_TAIL)
        gain = clamp(int(self.gain_var.get()), MIN_GAIN, MAX_GAIN)
        killdry = clamp(int(self.killdry_var.get()), 0, MAX_BOOL)
        safety = clamp(int(self.safety_var.get()), 0, MAX_BOOL)
        fx_mask = self._mask_from_ui()

        self._write16("wet_target", wet)
        self._write16("decay_target", decay)
        self._write16("gain_target", gain)
        self._write16("tail_target", tail)
        self._write16("killdry_target", killdry)
        self._write16("safety_target", safety)
        self._write32("fx_mask_target", fx_mask)
        seq = self._read32("seq")
        self._write32("seq", (seq + 1) & 0xFFFFFFFF)

    def apply_values(self) -> None:
        self.apply_job = None
        if self.target is None or self.syms is None:
            return
        try:
            self._write_controls()
            self.read_live_state()
        except Exception as e:
            self.append_log(f"写入失败: {e}")
            self.set_status("写入错误", "warn")

    def _set_ui_from_mask(self, mask: int) -> None:
        for key, _text, bit in FX_ITEMS:
            self.switch_vars[key].set(1 if ((mask >> bit) & 1) else 0)
        self._sync_fx_summary()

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
            self._set_ui_from_mask(fx_mask)
            self._sync_param_labels()
            self.append_log("已从板端读取当前参数")
            self.read_live_state()
        except Exception as e:
            self.append_log(f"读取板端参数失败: {e}")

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
            self.metrics_var.set(
                f"UR {ur} | OV {ov} | SAT {sat} | PPM {ppm} | RING {ring} | PKT {pkts}"
            )
            self.set_status("运行中", "ok")
        except Exception as e:
            self.append_log(f"状态读取失败: {e}")
            self.set_status("读取异常", "warn")

    def poll_loop(self) -> None:
        if self.target is None:
            return
        try:
            if str(self.target.get_state()) != "State.RUNNING":
                self.target.resume()
            self.read_live_state()
        except Exception as e:
            self.append_log(f"轮询异常: {e}")
            self.set_status("连接中断", "bad")
            self.disconnect()
            return
        self.poll_job = self.root.after(200, self.poll_loop)

    def on_close(self) -> None:
        self.disconnect()
        self.root.destroy()


def main() -> None:
    ap = argparse.ArgumentParser(description="STM32 Reverb SWD 调参 GUI")
    ap.add_argument("--probe", type=str, default="LU_2022_8888")
    ap.add_argument("--target", type=str, default="stm32f411ceux")
    ap.add_argument("--elf", type=Path, default=find_default_elf())
    args = ap.parse_args()

    root = tk.Tk()
    App(root, probe=args.probe, target=args.target, elf=args.elf)
    root.mainloop()


if __name__ == "__main__":
    main()
