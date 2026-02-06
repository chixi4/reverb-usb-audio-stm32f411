#!/usr/bin/env python3
import subprocess
import tkinter as tk
import time
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from pyocd.core.helpers import ConnectHelper


REQ_SYMBOLS = {
    "wet_target": "g_reverb_wet_target",
    "decay_target": "g_reverb_decay_target",
    "wet_applied": "g_reverb_wet_applied",
    "decay_applied": "g_reverb_decay_applied",
    "seq": "g_reverb_ctrl_seq",
    "ack": "g_reverb_ctrl_ack",
    "underruns": "g_underruns",
    "overruns": "g_overruns",
    "ppm": "g_dbg_rs_step_ppm",
    "sat": "g_reverb_sat_count",
    "ring": "g_usb_audio_ring_level_hw",
    "usb_pkts": "g_dbg_usb_packets",
}

OPT_SYMBOLS = {
    "gain_target": "g_reverb_gain_target",
    "gain_applied": "g_reverb_gain_applied",
}

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent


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


def load_symbols(elf_path: Path) -> dict:
    nm = find_nm_exe()
    p = subprocess.run([nm, "-n", str(elf_path)], capture_output=True, text=True, check=True)
    all_symbols = {}
    for line in p.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        try:
            addr = int(parts[0], 16)
        except ValueError:
            continue
        name = parts[2]
        all_symbols[name] = addr

    found = {}
    for key, sym in REQ_SYMBOLS.items():
        if sym in all_symbols:
            found[key] = all_symbols[sym]
    missing = [sym for k, sym in REQ_SYMBOLS.items() if k not in found]
    if missing:
        raise RuntimeError("Missing symbols in ELF: " + ", ".join(missing))

    for key, sym in OPT_SYMBOLS.items():
        if sym in all_symbols:
            found[key] = all_symbols[sym]
    return found


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Cathedral Reverb Console (SWD)")
        self.root.geometry("940x590")
        self.root.minsize(900, 560)

        self.palette = {
            "bg": "#0e1117",
            "panel": "#181e29",
            "panel2": "#202a39",
            "text": "#e6edf3",
            "muted": "#90a4b8",
            "accent": "#22d3ee",
            "accent2": "#f97316",
            "ok": "#22c55e",
            "warn": "#f59e0b",
            "bad": "#ef4444",
        }

        self.session = None
        self.target = None
        self.syms = None
        self.apply_job = None
        self.poll_job = None

        self.probe_var = tk.StringVar(value="LU_2022_8888")
        self.target_var = tk.StringVar(value="stm32f411ceux")
        self.elf_var = tk.StringVar(value=str(find_default_elf()))

        self.status_var = tk.StringVar(value="Disconnected")
        self.live_var = tk.StringVar(value="Applied W-- D-- G-- | Seq --/--")
        self.metrics_var = tk.StringVar(value="UR --  OV --  SAT --  PPM --  LVL --")

        self.wet_var = tk.IntVar(value=86)
        self.decay_var = tk.IntVar(value=93)
        self.gain_var = tk.IntVar(value=100)
        self.applied_wet_var = tk.IntVar(value=0)
        self.applied_decay_var = tk.IntVar(value=0)
        self.applied_gain_var = tk.IntVar(value=0)
        self.auto_tuning = False

        self._setup_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.on_slider()

    def _setup_styles(self):
        self.root.configure(bg=self.palette["bg"])
        style = ttk.Style()
        style.theme_use("clam")

        style.configure("Root.TFrame", background=self.palette["bg"])
        style.configure("Card.TFrame", background=self.palette["panel"])
        style.configure("Card2.TFrame", background=self.palette["panel2"])

        style.configure("Title.TLabel", background=self.palette["bg"], foreground=self.palette["text"], font=("Bahnschrift", 21, "bold"))
        style.configure("Sub.TLabel", background=self.palette["bg"], foreground=self.palette["muted"], font=("Bahnschrift", 11))

        style.configure("CardTitle.TLabel", background=self.palette["panel"], foreground=self.palette["text"], font=("Bahnschrift", 12, "bold"))
        style.configure("CardText.TLabel", background=self.palette["panel"], foreground=self.palette["muted"], font=("Bahnschrift", 10))
        style.configure("Value.TLabel", background=self.palette["panel2"], foreground=self.palette["text"], font=("Bahnschrift", 18, "bold"))
        style.configure("Small.TLabel", background=self.palette["panel2"], foreground=self.palette["muted"], font=("Bahnschrift", 10))

        style.configure("C.TButton", background=self.palette["accent"], foreground="#001018", font=("Bahnschrift", 10, "bold"), borderwidth=0, padding=8)
        style.map("C.TButton", background=[("active", "#67e8f9"), ("pressed", "#22d3ee")])

        style.configure("Ghost.TButton", background=self.palette["panel2"], foreground=self.palette["text"], font=("Bahnschrift", 10), borderwidth=0, padding=7)
        style.map("Ghost.TButton", background=[("active", "#2b394d"), ("pressed", "#344863")])

        style.configure("TEntry", fieldbackground="#111827", foreground=self.palette["text"], bordercolor="#334155", lightcolor="#334155", darkcolor="#334155", insertcolor=self.palette["accent"])

        style.configure("Scale.Horizontal.TScale", background=self.palette["panel2"], troughcolor="#253042")
        style.configure("TProgressbar", troughcolor="#1f2937", background=self.palette["accent"], borderwidth=0)

    def _build_ui(self):
        root_frame = ttk.Frame(self.root, style="Root.TFrame", padding=16)
        root_frame.pack(fill="both", expand=True)

        ttk.Label(root_frame, text="Cathedral Reverb Console", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(root_frame, text="STM32F411 / SWD live control · Wet + Decay + Gain", style="Sub.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 12))

        main = ttk.Frame(root_frame, style="Root.TFrame")
        main.grid(row=2, column=0, sticky="nsew")
        root_frame.rowconfigure(2, weight=1)
        root_frame.columnconfigure(0, weight=1)

        left = ttk.Frame(main, style="Card.TFrame", padding=14)
        right = ttk.Frame(main, style="Card2.TFrame", padding=14)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=3)
        main.columnconfigure(1, weight=2)
        main.rowconfigure(0, weight=1)

        self._build_left(left)
        self._build_right(right)

    def _build_left(self, parent: ttk.Frame):
        ttk.Label(parent, text="Connection", style="CardTitle.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")

        ttk.Label(parent, text="Probe ID", style="CardText.TLabel").grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Entry(parent, textvariable=self.probe_var, width=26).grid(row=1, column=1, sticky="we", pady=(10, 0))
        ttk.Label(parent, text="Target", style="CardText.TLabel").grid(row=1, column=2, sticky="w", padx=(10, 0), pady=(10, 0))
        ttk.Entry(parent, textvariable=self.target_var, width=16).grid(row=1, column=3, sticky="we", pady=(10, 0))

        ttk.Label(parent, text="ELF", style="CardText.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(parent, textvariable=self.elf_var).grid(row=2, column=1, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Button(parent, text="Browse", style="Ghost.TButton", command=self.pick_elf).grid(row=2, column=3, sticky="e", pady=(8, 0))

        conn = ttk.Frame(parent, style="Card.TFrame")
        conn.grid(row=3, column=0, columnspan=4, sticky="we", pady=(12, 0))
        ttk.Button(conn, text="Connect", style="C.TButton", command=self.connect).pack(side="left")
        ttk.Button(conn, text="Disconnect", style="Ghost.TButton", command=self.disconnect).pack(side="left", padx=(8, 0))
        self.auto_btn = ttk.Button(conn, text="Auto Tune", style="Ghost.TButton", command=self.start_auto_tune)
        self.auto_btn.pack(side="right", padx=(8, 0))
        ttk.Button(conn, text="Build Hint", style="Ghost.TButton", command=self.show_build_hint).pack(side="right")

        ttk.Separator(parent, orient="horizontal").grid(row=4, column=0, columnspan=4, sticky="we", pady=12)

        ttk.Label(parent, text="Reverb Controls", style="CardTitle.TLabel").grid(row=5, column=0, columnspan=4, sticky="w")

        ttk.Label(parent, text="Wet Mix", style="CardText.TLabel").grid(row=6, column=0, sticky="w", pady=(10, 0))
        self.wet_scale = ttk.Scale(parent, from_=0, to=100, variable=self.wet_var, command=self.on_slider)
        self.wet_scale.grid(row=6, column=1, columnspan=3, sticky="we", pady=(10, 0))

        ttk.Label(parent, text="Decay", style="CardText.TLabel").grid(row=7, column=0, sticky="w", pady=(10, 0))
        self.decay_scale = ttk.Scale(parent, from_=0, to=100, variable=self.decay_var, command=self.on_slider)
        self.decay_scale.grid(row=7, column=1, columnspan=3, sticky="we", pady=(10, 0))

        ttk.Label(parent, text="Output Gain (%)", style="CardText.TLabel").grid(row=8, column=0, sticky="w", pady=(10, 0))
        self.gain_scale = ttk.Scale(parent, from_=40, to=200, variable=self.gain_var, command=self.on_slider)
        self.gain_scale.grid(row=8, column=1, columnspan=3, sticky="we", pady=(10, 0))

        val = ttk.Frame(parent, style="Card2.TFrame", padding=10)
        val.grid(row=9, column=0, columnspan=4, sticky="we", pady=(12, 0))
        self.wet_lbl = ttk.Label(val, text="Wet 86", style="Value.TLabel")
        self.decay_lbl = ttk.Label(val, text="Decay 93", style="Value.TLabel")
        self.gain_lbl = ttk.Label(val, text="Gain 100%", style="Value.TLabel")
        self.wet_lbl.grid(row=0, column=0, sticky="w")
        self.decay_lbl.grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.gain_lbl.grid(row=0, column=2, sticky="w", padx=(16, 0))
        ttk.Label(val, text="Target values sent to firmware (20 Hz throttled)", style="Small.TLabel").grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

        presets = ttk.Frame(parent, style="Card.TFrame")
        presets.grid(row=10, column=0, columnspan=4, sticky="we", pady=(12, 0))
        ttk.Button(presets, text="Huge Tail", style="Ghost.TButton", command=lambda: self.set_preset(100, 100, 138)).pack(side="left")
        ttk.Button(presets, text="Cathedral", style="Ghost.TButton", command=lambda: self.set_preset(88, 95, 124)).pack(side="left", padx=(8, 0))
        ttk.Button(presets, text="Ambient", style="Ghost.TButton", command=lambda: self.set_preset(74, 86, 112)).pack(side="left", padx=(8, 0))
        ttk.Button(presets, text="Tight Room", style="Ghost.TButton", command=lambda: self.set_preset(35, 58, 100)).pack(side="left", padx=(8, 0))
        ttk.Button(presets, text="+6dB Boost", style="Ghost.TButton", command=lambda: self.set_gain_only(160)).pack(side="left", padx=(8, 0))

        for c in range(4):
            parent.columnconfigure(c, weight=1)

    def _build_right(self, parent: ttk.Frame):
        ttk.Label(parent, text="Live Telemetry", style="Value.TLabel").grid(row=0, column=0, sticky="w")

        status = tk.Frame(parent, bg=self.palette["panel2"], highlightthickness=0)
        status.grid(row=1, column=0, sticky="we", pady=(10, 0))
        self.status_dot = tk.Canvas(status, width=14, height=14, bg=self.palette["panel2"], highlightthickness=0)
        self.status_dot.pack(side="left", padx=(2, 8), pady=4)
        self.status_dot_oval = self.status_dot.create_oval(2, 2, 12, 12, fill=self.palette["bad"], outline="")
        self.status_label = tk.Label(status, textvariable=self.status_var, bg=self.palette["panel2"], fg=self.palette["text"], font=("Bahnschrift", 11, "bold"))
        self.status_label.pack(side="left", pady=2)

        ttk.Label(parent, textvariable=self.live_var, style="Small.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 10))
        ttk.Label(parent, textvariable=self.metrics_var, style="Small.TLabel").grid(row=3, column=0, sticky="w", pady=(0, 10))

        met = ttk.Frame(parent, style="Card2.TFrame", padding=10)
        met.grid(row=4, column=0, sticky="we")
        ttk.Label(met, text="Applied Wet", style="Small.TLabel").grid(row=0, column=0, sticky="w")
        self.wet_progress = ttk.Progressbar(met, maximum=100, variable=self.applied_wet_var)
        self.wet_progress.grid(row=1, column=0, sticky="we")
        ttk.Label(met, text="Applied Decay", style="Small.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.decay_progress = ttk.Progressbar(met, maximum=100, variable=self.applied_decay_var)
        self.decay_progress.grid(row=3, column=0, sticky="we")
        ttk.Label(met, text="Applied Gain (%)", style="Small.TLabel").grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.gain_progress = ttk.Progressbar(met, maximum=200, variable=self.applied_gain_var)
        self.gain_progress.grid(row=5, column=0, sticky="we")
        met.columnconfigure(0, weight=1)

        ttk.Label(parent, text="Session Log", style="Small.TLabel").grid(row=5, column=0, sticky="w", pady=(12, 6))
        self.log = tk.Text(
            parent,
            height=14,
            wrap="word",
            bg="#0b1220",
            fg="#cdd9e5",
            insertbackground=self.palette["accent"],
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 10),
        )
        self.log.grid(row=6, column=0, sticky="nsew")
        self.log.configure(state="disabled")

        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(6, weight=1)

    def append_log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def set_status(self, text: str, level: str = "warn"):
        self.status_var.set(text)
        if level == "ok":
            color = self.palette["ok"]
        elif level == "bad":
            color = self.palette["bad"]
        else:
            color = self.palette["warn"]
        self.status_dot.itemconfig(self.status_dot_oval, fill=color)

    def show_build_hint(self):
        hint = "Build firmware first:\n\npio run -e usb_audio"
        messagebox.showinfo("Build hint", hint)

    @staticmethod
    def _to_s32(v: int) -> int:
        v &= 0xFFFFFFFF
        if v & 0x80000000:
            return v - 0x100000000
        return v

    def write_params(self, wet: int, decay: int, gain: int):
        if self.target is None or self.syms is None:
            return
        self.target.write8(self.syms["wet_target"], wet)
        self.target.write8(self.syms["decay_target"], decay)
        if "gain_target" in self.syms:
            self.target.write8(self.syms["gain_target"], gain)
        seq = self.target.read32(self.syms["seq"]) & 0xFFFFFFFF
        self.target.write32(self.syms["seq"], (seq + 1) & 0xFFFFFFFF)

    def read_metrics(self) -> dict:
        if self.target is None or self.syms is None:
            return {}
        ur = self.target.read32(self.syms["underruns"]) & 0xFFFFFFFF
        ov = self.target.read32(self.syms["overruns"]) & 0xFFFFFFFF
        sat = self.target.read32(self.syms["sat"]) & 0xFFFFFFFF
        ppm = self._to_s32(self.target.read32(self.syms["ppm"]))
        lvl = self.target.read32(self.syms["ring"]) & 0xFFFFFFFF
        pkts = self.target.read32(self.syms["usb_pkts"]) & 0xFFFFFFFF
        return {"ur": ur, "ov": ov, "sat": sat, "ppm": ppm, "lvl": lvl, "pkts": pkts}

    def pick_elf(self):
        p = filedialog.askopenfilename(title="Choose firmware.elf", filetypes=[("ELF", "*.elf"), ("All", "*.*")])
        if p:
            self.elf_var.set(p)
            self.append_log(f"ELF selected: {p}")

    def set_preset(self, wet: int, decay: int, gain: int):
        self.wet_var.set(wet)
        self.decay_var.set(decay)
        self.gain_var.set(gain)
        self.on_slider()
        self.append_log(f"Preset -> Wet {wet}, Decay {decay}, Gain {gain}%")

    def set_gain_only(self, gain: int):
        self.gain_var.set(gain)
        self.on_slider()
        self.append_log(f"Gain preset -> {gain}%")

    def start_auto_tune(self):
        if self.target is None or self.syms is None:
            self.append_log("Auto tune skipped: not connected.")
            self.set_status("Auto tune requires connection", "warn")
            return
        if self.auto_tuning:
            return

        self.auto_tuning = True
        self.auto_btn.state(["disabled"])
        self.set_status("Auto tuning...", "warn")
        self.append_log("Auto tune started. Keep music playing for valid telemetry.")
        self.root.after(50, self.run_auto_tune)

    def measure_candidate(self, wet: int, decay: int) -> dict:
        self.wet_var.set(wet)
        self.decay_var.set(decay)
        gain = max(40, min(200, int(self.gain_var.get())))
        self.wet_lbl.config(text=f"Wet {wet}")
        self.decay_lbl.config(text=f"Decay {decay}")
        self.gain_lbl.config(text=f"Gain {gain}%")
        self.write_params(wet, decay, gain)

        settle_s = 0.20
        t_settle = time.time() + settle_s
        while time.time() < t_settle:
            self.read_live_state()
            self.root.update_idletasks()
            self.root.update()
            time.sleep(0.03)

        start = self.read_metrics()
        if not start:
            return {"score": 10**9, "wet": wet, "decay": decay}

        ppm_abs_acc = 0.0
        ppm_n = 0
        sample_s = 0.90
        t_end = time.time() + sample_s
        while time.time() < t_end:
            cur = self.read_metrics()
            if cur:
                ppm_abs_acc += abs(float(cur["ppm"]))
                ppm_n += 1
            self.read_live_state()
            self.root.update_idletasks()
            self.root.update()
            time.sleep(0.08)

        end = self.read_metrics()
        if not end:
            return {"score": 10**9, "wet": wet, "decay": decay}

        ur_d = int(end["ur"] - start["ur"])
        ov_d = int(end["ov"] - start["ov"])
        sat_d = int(end["sat"] - start["sat"])
        pkt_d = int(end["pkts"] - start["pkts"])
        ppm_avg = (ppm_abs_acc / ppm_n) if ppm_n > 0 else abs(float(end["ppm"]))
        sat_per_pkt = float(sat_d) / float(pkt_d if pkt_d > 0 else 1)

        penalty = 0.0
        penalty += (ur_d + ov_d) * 40000.0
        penalty += sat_per_pkt * 3200.0
        penalty += ppm_avg * 2.0
        reward = (wet * 0.9) + (decay * 1.1)
        score = penalty - reward

        return {
            "wet": wet,
            "decay": decay,
            "score": score,
            "ur_d": ur_d,
            "ov_d": ov_d,
            "sat_d": sat_d,
            "sat_per_pkt": sat_per_pkt,
            "ppm_avg": ppm_avg,
            "pkt_d": pkt_d,
        }

    def run_auto_tune(self):
        best = None
        try:
            candidates = [
                (100, 100),
                (96, 98),
                (92, 96),
                (88, 94),
                (84, 92),
                (80, 90),
                (76, 88),
                (72, 86),
                (68, 84),
            ]

            for wet, decay in candidates:
                r = self.measure_candidate(wet, decay)
                if "ur_d" in r:
                    self.append_log(
                        f"Try W{wet}/D{decay}: UR+{r['ur_d']} OV+{r['ov_d']} "
                        f"SAT+{r['sat_d']} SAT/PKT {r['sat_per_pkt']:.2f} "
                        f"PPM|avg| {r['ppm_avg']:.0f} score {r['score']:.1f}"
                    )
                if (best is None) or (r["score"] < best["score"]):
                    best = r

                stable = (
                    r.get("ur_d", 99) == 0
                    and r.get("ov_d", 99) == 0
                    and r.get("sat_per_pkt", 999.0) < 0.8
                    and r.get("ppm_avg", 99999.0) < 900.0
                    and r.get("pkt_d", 0) > 300
                )
                if stable:
                    best = r
                    self.append_log("Early stop: reached stable high-tail candidate.")
                    break

            if best is None:
                raise RuntimeError("No candidate result.")

            best_wet = int(best["wet"])
            best_decay = int(best["decay"])
            best_gain = max(40, min(200, int(self.gain_var.get())))
            self.write_params(best_wet, best_decay, best_gain)
            self.wet_var.set(best_wet)
            self.decay_var.set(best_decay)
            self.gain_var.set(best_gain)
            self.wet_lbl.config(text=f"Wet {best_wet}")
            self.decay_lbl.config(text=f"Decay {best_decay}")
            self.gain_lbl.config(text=f"Gain {best_gain}%")
            self.read_live_state()
            self.append_log(f"Auto tune done -> W{best_wet} D{best_decay} G{best_gain}%")
            self.set_status(f"Auto tuned W{best_wet} D{best_decay} G{best_gain}%", "ok")
        except Exception as e:
            self.append_log(f"Auto tune failed: {e}")
            self.set_status(f"Auto tune failed: {e}", "bad")
        finally:
            self.auto_tuning = False
            self.auto_btn.state(["!disabled"])

    def on_slider(self, _evt=None):
        wet = int(self.wet_var.get())
        decay = int(self.decay_var.get())
        gain = int(self.gain_var.get())
        self.wet_lbl.config(text=f"Wet {wet}")
        self.decay_lbl.config(text=f"Decay {decay}")
        self.gain_lbl.config(text=f"Gain {gain}%")

        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
        self.apply_job = self.root.after(50, self.apply_values)

    def connect(self):
        try:
            elf_path = Path(self.elf_var.get()).resolve()
            if not elf_path.exists():
                raise RuntimeError(
                    "ELF not found: "
                    f"{elf_path}\n"
                    "Build first with: pio run -e usb_audio"
                )
            self.syms = load_symbols(elf_path)
            if "gain_target" not in self.syms:
                self.append_log("Firmware has no gain symbol; GUI will control Wet/Decay only.")

            self.session = ConnectHelper.session_with_chosen_probe(
                unique_id=self.probe_var.get().strip(),
                target_override=self.target_var.get().strip(),
                blocking=False,
            )
            if self.session is None:
                raise RuntimeError("Probe not found")
            self.session.open()
            self.target = self.session.target
            self.target.resume()

            self.set_status("Connected", "ok")
            self.append_log("Connected to target.")
            self.auto_btn.state(["!disabled"])
            self.read_live_state()
            self.poll_loop()
        except Exception as e:
            self.disconnect()
            self.append_log(f"Connect failed: {e}")
            messagebox.showerror("Connect failed", str(e))

    def disconnect(self):
        if self.poll_job is not None:
            self.root.after_cancel(self.poll_job)
            self.poll_job = None
        try:
            if self.session is not None:
                self.session.close()
        except Exception:
            pass
        self.session = None
        self.target = None
        self.auto_tuning = False
        if hasattr(self, "auto_btn"):
            self.auto_btn.state(["!disabled"])
        self.set_status("Disconnected", "bad")

    def apply_values(self):
        self.apply_job = None
        if self.target is None or self.syms is None or self.auto_tuning:
            return
        try:
            wet = max(0, min(100, int(self.wet_var.get())))
            decay = max(0, min(100, int(self.decay_var.get())))
            gain = max(40, min(200, int(self.gain_var.get())))
            self.write_params(wet, decay, gain)
            self.read_live_state()
        except Exception as e:
            self.set_status(f"Write error: {e}", "warn")
            self.append_log(f"Write error: {e}")

    def read_live_state(self):
        if self.target is None or self.syms is None:
            return
        try:
            wet = self.target.read8(self.syms["wet_applied"]) & 0xFF
            decay = self.target.read8(self.syms["decay_applied"]) & 0xFF
            gain = int(self.gain_var.get())
            if "gain_applied" in self.syms:
                gain = self.target.read8(self.syms["gain_applied"]) & 0xFF
            seq = self.target.read32(self.syms["seq"]) & 0xFFFFFFFF
            ack = self.target.read32(self.syms["ack"]) & 0xFFFFFFFF
            m = self.read_metrics()
            self.applied_wet_var.set(wet)
            self.applied_decay_var.set(decay)
            self.applied_gain_var.set(gain)
            self.live_var.set(f"Applied W{wet} D{decay} G{gain}% | Seq {ack}/{seq}")
            if m:
                self.metrics_var.set(
                    f"UR {m['ur']}  OV {m['ov']}  SAT {m['sat']}  PPM {m['ppm']}  LVL {m['lvl']}"
                )
        except Exception as e:
            self.set_status(f"Read error: {e}", "warn")
            self.append_log(f"Read error: {e}")

    def poll_loop(self):
        self.read_live_state()
        self.poll_job = self.root.after(250, self.poll_loop)

    def on_close(self):
        self.disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
