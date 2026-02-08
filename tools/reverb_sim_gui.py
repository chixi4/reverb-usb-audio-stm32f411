#!/usr/bin/env python3
import argparse
import math
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import numpy as np
import sounddevice as sd

from reverb_offline_compare import (
    FX_SWITCH_KEYS,
    CurrentReverbSim,
    StableReverbSim,
    normalize_fx_switches,
    read_wav_mono_i16,
)
from reverb_native import create_firmware_current_processor

MAX_WET_DECAY = 1200
MAX_TAIL = 1200
MIN_GAIN = 40
MAX_GAIN = 400
DEFAULT_WET = 100
DEFAULT_DECAY = 0
DEFAULT_TAIL = 1200
DEFAULT_GAIN = 170
DEFAULT_KILLDRY = 1
DEFAULT_SAFETY = 1
DEFAULT_ALGO = "current"
DEFAULT_OUTPUT_LABEL = "系统默认输出"
FX_SWITCH_LABELS = {
    "input_dc": "输入DC阻断",
    "predelay": "前级延时",
    "early": "早期反射",
    "diffuser": "扩散器",
    "modulation": "延时调制",
    "feedback": "反馈回路",
    "tone": "色彩滤波",
    "output_dc": "输出DC阻断",
    "noise_gate": "静音门限",
    "adaptive_norm": "自适应归一",
    "washout": "冲刷增强",
    "limiter": "限幅保护",
}


def clamp(v: int, lo: int, hi: int) -> int:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def format_seconds(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    s = int(sec % 60)
    return f"{m:02d}:{s:02d}"


class ReverbEngine:
    def __init__(self, wet: int, decay: int, tail: int, gain: int, killdry: int, safety: int, algo: str):
        self._lock = threading.Lock()
        self._samples = None
        self._sample_rate = 48000
        self._position = 0
        self._playing = False
        self._loop = True
        self._stream = None
        self._device = None
        self._status = "空闲"
        self._meter_peak = 0.0
        self._meter_rms = 0.0
        self._clip_count = 0

        self._wet = clamp(wet, 0, MAX_WET_DECAY)
        self._decay = clamp(decay, 0, MAX_WET_DECAY)
        self._tail = clamp(tail, 0, MAX_TAIL)
        self._gain = clamp(gain, MIN_GAIN, MAX_GAIN)
        self._killdry = 1 if int(killdry) else 0
        self._safety = 1 if int(safety) else 0
        self._algo = algo if algo in ("current", "stable") else DEFAULT_ALGO
        self._fx_switches = normalize_fx_switches(None)
        self._current_backend = "python"
        self._current_backend_error = ""
        self._processor = self._new_processor(self._sample_rate)

    def _new_processor(self, sample_rate: int):
        if self._algo == "stable":
            self._current_backend = "stable-python"
            self._current_backend_error = ""
            proc = StableReverbSim(
                sample_rate,
                self._wet,
                self._decay,
                min(self._gain, 200),
                self._tail,
                self._killdry,
                self._safety,
            )
        else:
            try:
                proc = create_firmware_current_processor(
                    sample_rate_hz=sample_rate,
                    wet=self._wet,
                    decay=self._decay,
                    gain=self._gain,
                    tail=self._tail,
                    killdry=self._killdry,
                    safety=self._safety,
                    switches=self._fx_switches,
                )
                self._current_backend = "firmware-native"
                self._current_backend_error = ""
            except Exception as e:
                proc = CurrentReverbSim(
                    sample_rate,
                    self._wet,
                    self._decay,
                    self._gain,
                    self._tail,
                    self._killdry,
                    self._safety,
                )
                self._current_backend = "python-fallback"
                self._current_backend_error = str(e)
        if hasattr(proc, "set_switches"):
            try:
                proc.set_switches(self._fx_switches)
            except Exception:
                pass
        return proc

    def set_switches(self, switches: dict | None) -> None:
        normalized = normalize_fx_switches(switches)
        with self._lock:
            self._fx_switches = normalized
            proc = self._processor
        if proc is not None and hasattr(proc, "set_switches"):
            try:
                proc.set_switches(normalized)
            except Exception:
                pass

    def get_switches(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._fx_switches)

    def set_switch(self, key: str, enabled: bool) -> None:
        if key not in FX_SWITCH_KEYS:
            return
        sw = self.get_switches()
        sw[key] = bool(enabled)
        self.set_switches(sw)

    def set_all_switches(self, enabled: bool) -> None:
        sw = {k: bool(enabled) for k in FX_SWITCH_KEYS}
        self.set_switches(sw)

    def _fallback_wash(self) -> float:
        wet = self._wet
        decay = self._decay
        tail = self._tail
        w = 0.0
        d = 0.0
        t = 0.0
        if wet > 450:
            den = float(MAX_WET_DECAY - 450)
            if den < 1.0:
                den = 1.0
            w = float(wet - 450) / den
        if decay > 500:
            den = float(MAX_WET_DECAY - 500)
            if den < 1.0:
                den = 1.0
            d = float(decay - 500) / den
        if tail > 500:
            den = float(MAX_TAIL - 500)
            if den < 1.0:
                den = 1.0
            t = float(tail - 500) / den
        w = min(max(w, 0.0), 1.0)
        d = min(max(d, 0.0), 1.0)
        t = min(max(t, 0.0), 1.0)
        x = (0.60 * w) + (0.25 * d) + (0.15 * t)
        if x > 1.0:
            x = 1.0
        wash = x * x
        if self._killdry:
            wash = wash + ((1.0 - wash) * 0.85)
            if wash > 1.0:
                wash = 1.0
        return wash

    def _close_stream(self) -> None:
        stream = None
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _open_stream(self, sample_rate: int) -> None:
        self._close_stream()
        stream = sd.OutputStream(
            samplerate=sample_rate,
            channels=2,
            dtype="float32",
            blocksize=768,
            latency="high",
            callback=self._callback,
            device=self._device,
        )
        stream.start()
        with self._lock:
            self._stream = stream

    def _callback(self, outdata, frames, _time_info, status):
        if status:
            with self._lock:
                self._status = f"音频状态: {status}"

        outdata.fill(0.0)
        with self._lock:
            if self._samples is None or self._processor is None or not self._playing:
                self._meter_peak *= 0.92
                self._meter_rms *= 0.96
                return

            n = len(self._samples)
            pos = self._position
            block_peak = 0.0
            block_energy = 0.0
            block_count = 0
            block_clip = 0
            if hasattr(self._processor, "process_block_i16"):
                in_block = np.zeros(frames, dtype=np.int16)
                fill = 0
                while fill < frames:
                    if pos >= n:
                        if self._loop:
                            pos = 0
                        else:
                            self._playing = False
                            break
                    chunk = min(frames - fill, n - pos)
                    if chunk <= 0:
                        break
                    in_block[fill : fill + chunk] = self._samples[pos : pos + chunk]
                    fill += chunk
                    pos += chunk
                if fill > 0:
                    try:
                        out_i16 = self._processor.process_block_i16(in_block[:fill])
                    except Exception as e:
                        self._status = f"native reverb error: {e}"
                        self._playing = False
                        out_i16 = np.zeros(fill, dtype=np.int16)
                    yf = out_i16.astype(np.float32) * (1.0 / 32768.0)
                    outdata[:fill, 0] = yf
                    outdata[:fill, 1] = yf
                    abs_y = np.abs(yf)
                    if abs_y.size > 0:
                        block_peak = float(abs_y.max())
                        block_energy = float(np.dot(yf, yf))
                        block_count = int(fill)
                        block_clip = int(np.count_nonzero(abs_y >= 0.995))
            else:
                for i in range(frames):
                    if pos >= n:
                        if self._loop:
                            pos = 0
                        else:
                            self._playing = False
                            break
                    y = self._processor.process_sample(int(self._samples[pos]))
                    pos += 1
                    yf = float(y) / 32768.0
                    outdata[i, 0] = yf
                    outdata[i, 1] = yf
                    ay = abs(yf)
                    if ay > block_peak:
                        block_peak = ay
                    block_energy += yf * yf
                    block_count += 1
                    if ay >= 0.995:
                        block_clip += 1
            self._position = pos
            if block_count > 0:
                block_rms = math.sqrt(block_energy / float(block_count))
                self._meter_peak = max(block_peak, self._meter_peak * 0.86)
                self._meter_rms = (self._meter_rms * 0.88) + (0.12 * block_rms)
                self._clip_count += block_clip
            else:
                self._meter_peak *= 0.90
                self._meter_rms *= 0.95

    def _processor_state(self) -> dict:
        proc = self._processor
        if proc is None:
            return {}

        def get_float(name: str):
            if not hasattr(proc, name):
                return None
            try:
                return float(getattr(proc, name))
            except Exception:
                return None

        sat_count = 0
        if hasattr(proc, "sat_count"):
            try:
                sat_count = int(getattr(proc, "sat_count"))
            except Exception:
                sat_count = 0

        wet_pct = None
        decay_pct = None
        tail_pct = None
        gain_pct = None
        killdry = None
        try:
            if hasattr(proc, "wet_pct"):
                wet_pct = int(getattr(proc, "wet_pct"))
            if hasattr(proc, "decay_pct"):
                decay_pct = int(getattr(proc, "decay_pct"))
            if hasattr(proc, "tail_pct"):
                tail_pct = int(getattr(proc, "tail_pct"))
            if hasattr(proc, "gain_pct"):
                gain_pct = int(getattr(proc, "gain_pct"))
            if hasattr(proc, "killdry"):
                killdry = int(getattr(proc, "killdry"))
        except Exception:
            pass

        switches = dict(self._fx_switches)
        wash = None
        try:
            if switches.get("washout", True):
                if wet_pct is not None and decay_pct is not None and tail_pct is not None:
                    if hasattr(proc, "_map_washout"):
                        wash = float(proc._map_washout(wet_pct, decay_pct, tail_pct))
                        if killdry:
                            wash = wash + ((1.0 - wash) * 0.85)
                            if wash > 1.0:
                                wash = 1.0
                    else:
                        wash = self._fallback_wash()
            else:
                wash = 0.0
        except Exception:
            wash = self._fallback_wash() if switches.get("washout", True) else 0.0

        return {
            "backend": self._current_backend,
            "backend_error": self._current_backend_error,
            "wet_pct": wet_pct,
            "decay_pct": decay_pct,
            "tail_pct": tail_pct,
            "gain_pct": gain_pct,
            "killdry": killdry,
            "wet_cur": get_float("wet_cur"),
            "wet_tgt": get_float("wet_tgt"),
            "fb_cur": get_float("fb_cur"),
            "fb_tgt": get_float("fb_tgt"),
            "tail_cur": get_float("tail_cur"),
            "tail_tgt": get_float("tail_tgt"),
            "gain_cur": get_float("gain_cur"),
            "gain_tgt": get_float("gain_tgt"),
            "damp_cur": get_float("damp_cur"),
            "damp_tgt": get_float("damp_tgt"),
            "damp_lo_cur": get_float("damp_lo_cur"),
            "damp_lo_tgt": get_float("damp_lo_tgt"),
            "damp_hi_cur": get_float("damp_hi_cur"),
            "damp_hi_tgt": get_float("damp_hi_tgt"),
            "tone_cur": get_float("tone_cur"),
            "tone_tgt": get_float("tone_tgt"),
            "killdry_cur": get_float("killdry_cur"),
            "killdry_tgt": get_float("killdry_tgt"),
            "noise_gate": get_float("noise_gate"),
            "norm_cur": get_float("norm_cur"),
            "norm_tgt": get_float("norm_tgt"),
            "mod_scale_cur": get_float("mod_scale_cur"),
            "mod_scale_tgt": get_float("mod_scale_tgt"),
            "wash": wash,
            "sat_count": sat_count,
            "switches": switches,
        }

    def load_wav(self, path: Path) -> tuple[int, int]:
        samples, sr = read_wav_mono_i16(path)
        if len(samples) == 0:
            raise RuntimeError("WAV 文件没有采样数据")
        self._open_stream(sr)
        with self._lock:
            self._samples = samples
            self._sample_rate = sr
            self._position = 0
            self._processor = self._new_processor(sr)
            self._status = f"已加载 {path.name} ({sr} Hz)"
            self._meter_peak = 0.0
            self._meter_rms = 0.0
            self._clip_count = 0
        return len(samples), sr

    def close(self) -> None:
        self._close_stream()
        with self._lock:
            self._playing = False

    def play(self) -> None:
        with self._lock:
            if self._samples is None:
                raise RuntimeError("请先加载 WAV 文件")
            self._playing = True

    def pause(self) -> None:
        with self._lock:
            self._playing = False

    def stop(self) -> None:
        with self._lock:
            self._playing = False
            self._position = 0

    def set_loop(self, enabled: bool) -> None:
        with self._lock:
            self._loop = bool(enabled)

    def set_params(self, wet: int, decay: int, tail: int, gain: int, killdry: int, safety: int) -> None:
        wet = clamp(wet, 0, MAX_WET_DECAY)
        decay = clamp(decay, 0, MAX_WET_DECAY)
        tail = clamp(tail, 0, MAX_TAIL)
        gain = clamp(gain, MIN_GAIN, MAX_GAIN)
        killdry = 1 if int(killdry) else 0
        safety = 1 if int(safety) else 0
        with self._lock:
            self._wet = wet
            self._decay = decay
            self._tail = tail
            self._gain = gain
            self._killdry = killdry
            self._safety = safety
            if self._processor is not None:
                self._processor.set_params(
                    wet,
                    decay,
                    min(gain, 200) if self._algo == "stable" else gain,
                    tail,
                    killdry,
                    safety,
                )

    def set_algo(self, algo: str) -> None:
        if algo not in ("current", "stable"):
            return
        with self._lock:
            if algo == self._algo:
                return
            self._algo = algo
            self._processor = self._new_processor(self._sample_rate)

    def set_output_device(self, device_index: int | None) -> None:
        with self._lock:
            self._device = device_index
            sample_rate = self._sample_rate
            has_audio = self._samples is not None
        if has_audio:
            self._open_stream(sample_rate)

    def has_audio(self) -> bool:
        with self._lock:
            return self._samples is not None

    def state(self) -> dict:
        with self._lock:
            n = 0 if self._samples is None else len(self._samples)
            sr = self._sample_rate
            pos = self._position
            playing = self._playing
            algo = self._algo
            wet = self._wet
            decay = self._decay
            tail = self._tail
            gain = self._gain
            killdry = self._killdry
            safety = self._safety
            status = self._status
            meter_peak = self._meter_peak
            meter_rms = self._meter_rms
            clip_count = self._clip_count
            proc = self._processor_state()
            current_gain = self._gain
            stable_gain = min(self._gain, 200)
            backend = self._current_backend
            backend_error = self._current_backend_error
        return {
            "samples": n,
            "sample_rate": sr,
            "position": pos,
            "playing": playing,
            "algo": algo,
            "wet": wet,
            "decay": decay,
            "tail": tail,
            "gain": gain,
            "killdry": killdry,
            "safety": safety,
            "status": status,
            "meter_peak": meter_peak,
            "meter_rms": meter_rms,
            "clip_count": clip_count,
            "algo_current_active": 1 if algo == "current" else 0,
            "algo_stable_active": 1 if algo == "stable" else 0,
            "algo_current_gain": current_gain,
            "algo_stable_gain": stable_gain,
            "current_backend": backend,
            "current_backend_error": backend_error,
            "proc": proc,
        }


class App:
    def __init__(
        self,
        root: tk.Tk,
        wav: Path | None,
        wet: int,
        decay: int,
        tail: int,
        gain: int,
        killdry: int,
        safety: int,
        algo: str,
    ):
        self.root = root
        self.root.title("混响实时仿真")
        self.root.geometry("1240x780")
        self.root.minsize(980, 640)
        self.root.configure(bg="#111827")

        self.engine = ReverbEngine(
            wet=wet,
            decay=decay,
            tail=tail,
            gain=gain,
            killdry=killdry,
            safety=safety,
            algo=algo,
        )
        self.apply_job = None
        self.ui_poll_job = None
        self.device_map = {}

        self.wav_var = tk.StringVar(value=str(wav) if wav else "")
        self.status_var = tk.StringVar(value="就绪")
        self.time_var = tk.StringVar(value="00:00 / 00:00")
        self.device_var = tk.StringVar(value=DEFAULT_OUTPUT_LABEL)
        self.loop_var = tk.BooleanVar(value=True)
        self.algo_var = tk.StringVar(value=algo)
        self.wet_var = tk.IntVar(value=clamp(wet, 0, MAX_WET_DECAY))
        self.decay_var = tk.IntVar(value=clamp(decay, 0, MAX_WET_DECAY))
        self.tail_var = tk.IntVar(value=clamp(tail, 0, MAX_TAIL))
        self.gain_var = tk.IntVar(value=clamp(gain, MIN_GAIN, MAX_GAIN))
        self.killdry_var = tk.IntVar(value=1 if int(killdry) else 0)
        self.safety_var = tk.IntVar(value=1 if int(safety) else 0)
        self.algo_current_var = tk.StringVar(value="")
        self.algo_stable_var = tk.StringVar(value="")
        self.proc_status_var = tk.StringVar(value="")
        self.proc_adapt_var = tk.StringVar(value="")
        self.proc_switch_var = tk.StringVar(value=self._format_switch_status(self.engine.get_switches()))
        self.proc_sat_var = tk.StringVar(value="SAT 0 | CLIP 0")
        self.metric_vars = {
            "peak": tk.DoubleVar(value=0.0),
            "rms": tk.DoubleVar(value=0.0),
            "wet": tk.DoubleVar(value=0.0),
            "fb": tk.DoubleVar(value=0.0),
            "tail": tk.DoubleVar(value=0.0),
            "gate": tk.DoubleVar(value=0.0),
            "norm": tk.DoubleVar(value=0.0),
            "mod": tk.DoubleVar(value=0.0),
        }
        self.metric_text_vars = {k: tk.StringVar(value="--") for k in self.metric_vars}
        self.fx_switch_vars = {
            k: tk.IntVar(value=1 if self.engine.get_switches().get(k, True) else 0) for k in FX_SWITCH_KEYS
        }

        self._setup_style()
        self._build_ui()

        if wav is not None and wav.exists():
            self.load_file(wav)

        self.append_log(
            f"默认启动参数 -> W{self.wet_var.get()} D{self.decay_var.get()} "
            f"T{self.tail_var.get()} G{self.gain_var.get()} "
            f"KD{self.killdry_var.get()} SAFE{self.safety_var.get()} ALGO {self.algo_var.get()}"
        )
        self.ui_poll_job = self.root.after(120, self.poll_state)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#111827")
        style.configure("Panel.TFrame", background="#1f2937")
        style.configure("TLabel", background="#111827", foreground="#e5e7eb", font=("Bahnschrift", 10))
        style.configure("Panel.TLabel", background="#1f2937", foreground="#d1d5db", font=("Bahnschrift", 10))
        style.configure("Title.TLabel", background="#111827", foreground="#f8fafc", font=("Bahnschrift", 18, "bold"))
        style.configure("Small.TLabel", background="#1f2937", foreground="#9ca3af", font=("Consolas", 10))
        style.configure("TEntry", fieldbackground="#0b1220", foreground="#f8fafc")
        style.configure("TButton", font=("Bahnschrift", 10))
        style.configure("Accent.TButton", background="#22d3ee", foreground="#001018", borderwidth=0)
        style.map("Accent.TButton", background=[("active", "#67e8f9"), ("pressed", "#22d3ee")])
        style.configure("TScale", background="#1f2937", troughcolor="#334155")
        style.configure(
            "State.Horizontal.TProgressbar",
            troughcolor="#0b1220",
            background="#22d3ee",
            lightcolor="#67e8f9",
            darkcolor="#0891b2",
            bordercolor="#334155",
        )

    def _build_ui(self):
        root = ttk.Frame(self.root, padding=14)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=4, minsize=430)
        root.columnconfigure(1, weight=6, minsize=520)
        root.rowconfigure(1, weight=1)

        ttk.Label(root, text="PC 混响仿真（实时）", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w"
        )

        left = ttk.Frame(root, style="Panel.TFrame", padding=12)
        right = ttk.Frame(root, style="Panel.TFrame", padding=12)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(10, 0))
        right.grid(row=1, column=1, sticky="nsew", pady=(10, 0))
        left.columnconfigure(0, weight=0)
        left.columnconfigure(1, weight=1)
        left.columnconfigure(2, weight=0)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(9, weight=1)

        ttk.Label(left, text="WAV 文件", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(left, textvariable=self.wav_var).grid(row=0, column=1, sticky="we", padx=(8, 8))
        ttk.Button(left, text="浏览", command=self.pick_file).grid(row=0, column=2, sticky="e")

        ttk.Label(left, text="输出设备", style="Panel.TLabel").grid(row=1, column=0, sticky="w", pady=(10, 0))
        self.device_combo = ttk.Combobox(left, textvariable=self.device_var, state="readonly")
        self.device_combo.grid(row=1, column=1, sticky="we", padx=(8, 8), pady=(10, 0))
        self.device_combo.bind("<<ComboboxSelected>>", self.on_device_selected)
        ttk.Button(left, text="刷新", command=self.refresh_devices).grid(row=1, column=2, sticky="e", pady=(10, 0))

        ttk.Label(left, text="算法", style="Panel.TLabel").grid(row=2, column=0, sticky="w", pady=(10, 0))
        algo_wrap = ttk.Frame(left, style="Panel.TFrame")
        algo_wrap.grid(row=2, column=1, columnspan=2, sticky="we", pady=(10, 0))
        algo_wrap.columnconfigure(0, weight=1)
        ttk.Radiobutton(
            algo_wrap,
            text="当前算法（工作区）",
            variable=self.algo_var,
            value="current",
            command=self.on_algo_changed,
        ).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            algo_wrap,
            text="稳定算法（基线）",
            variable=self.algo_var,
            value="stable",
            command=self.on_algo_changed,
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        transport = ttk.Frame(left, style="Panel.TFrame")
        transport.grid(row=3, column=0, columnspan=3, sticky="we", pady=(14, 0))
        transport.columnconfigure(0, weight=1)
        transport.columnconfigure(1, weight=1)
        ttk.Button(transport, text="加载", style="Accent.TButton", command=self.load_from_entry).grid(
            row=0, column=0, sticky="we"
        )
        ttk.Button(transport, text="播放", command=self.play).grid(row=0, column=1, sticky="we", padx=(8, 0))
        ttk.Button(transport, text="暂停", command=self.pause).grid(row=1, column=0, sticky="we", pady=(8, 0))
        ttk.Button(transport, text="停止", command=self.stop).grid(
            row=1, column=1, sticky="we", padx=(8, 0), pady=(8, 0)
        )
        ttk.Checkbutton(transport, text="循环", variable=self.loop_var, command=self.on_loop_changed).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )

        ttk.Separator(left, orient="horizontal").grid(row=4, column=0, columnspan=3, sticky="we", pady=12)

        self.wet_lbl = ttk.Label(left, text="", style="Panel.TLabel")
        self.decay_lbl = ttk.Label(left, text="", style="Panel.TLabel")
        self.tail_lbl = ttk.Label(left, text="", style="Panel.TLabel")
        self.gain_lbl = ttk.Label(left, text="", style="Panel.TLabel")

        self.wet_lbl.grid(row=5, column=0, sticky="w")
        ttk.Scale(left, from_=0, to=MAX_WET_DECAY, variable=self.wet_var, command=self.on_slider).grid(
            row=5, column=1, columnspan=2, sticky="we", pady=(2, 0)
        )
        self.decay_lbl.grid(row=6, column=0, sticky="w", pady=(10, 0))
        ttk.Scale(left, from_=0, to=MAX_WET_DECAY, variable=self.decay_var, command=self.on_slider).grid(
            row=6, column=1, columnspan=2, sticky="we", pady=(12, 0)
        )
        self.tail_lbl.grid(row=7, column=0, sticky="w", pady=(10, 0))
        ttk.Scale(left, from_=0, to=MAX_TAIL, variable=self.tail_var, command=self.on_slider).grid(
            row=7, column=1, columnspan=2, sticky="we", pady=(12, 0)
        )
        self.gain_lbl.grid(row=8, column=0, sticky="w", pady=(10, 0))
        ttk.Scale(left, from_=MIN_GAIN, to=MAX_GAIN, variable=self.gain_var, command=self.on_slider).grid(
            row=8, column=1, columnspan=2, sticky="we", pady=(12, 0)
        )

        opts = ttk.Frame(left, style="Panel.TFrame")
        opts.grid(row=9, column=0, columnspan=3, sticky="we", pady=(10, 0))
        opts.columnconfigure(0, weight=1)
        ttk.Checkbutton(
            opts,
            text="Kill Dry (仅混响)",
            variable=self.killdry_var,
            command=self.on_slider,
        ).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(
            opts,
            text="防爆音保护",
            variable=self.safety_var,
            command=self.on_slider,
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        preset = ttk.Frame(left, style="Panel.TFrame")
        preset.grid(row=10, column=0, columnspan=3, sticky="we", pady=(14, 0))
        preset.columnconfigure(0, weight=1)
        preset.columnconfigure(1, weight=1)
        ttk.Button(preset, text="超长尾音", command=lambda: self.apply_preset(170, 180, 220, 220)).grid(
            row=0, column=0, sticky="we"
        )
        ttk.Button(preset, text="现代大厅", command=lambda: self.apply_preset(135, 145, 160, 160)).grid(
            row=0, column=1, sticky="we", padx=(8, 0)
        )
        ttk.Button(preset, text="稳定保守", command=lambda: self.apply_preset(90, 100, 95, 120)).grid(
            row=1, column=0, sticky="we", pady=(8, 0)
        )
        ttk.Button(preset, text="WASHOUT", command=lambda: self.apply_preset(1150, 1100, 1200, 170, 1)).grid(
            row=1, column=1, sticky="we", padx=(8, 0), pady=(8, 0)
        )

        fx = ttk.Frame(left, style="Panel.TFrame")
        fx.grid(row=11, column=0, columnspan=3, sticky="we", pady=(14, 0))
        fx.columnconfigure(0, weight=1)
        fx.columnconfigure(1, weight=1)
        ttk.Label(fx, text="算法模块开关", style="Panel.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        for idx, key in enumerate(FX_SWITCH_KEYS):
            r = 1 + (idx // 2)
            c = idx % 2
            ttk.Checkbutton(
                fx,
                text=FX_SWITCH_LABELS.get(key, key),
                variable=self.fx_switch_vars[key],
                command=self.on_fx_switch_changed,
            ).grid(row=r, column=c, sticky="w", padx=(0, 8), pady=(2, 0))
        fx_ctrl = ttk.Frame(fx, style="Panel.TFrame")
        fx_ctrl.grid(row=1 + ((len(FX_SWITCH_KEYS) + 1) // 2), column=0, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Button(fx_ctrl, text="全部开启", command=self.fx_all_on).pack(side="left")
        ttk.Button(fx_ctrl, text="全部关闭", command=self.fx_all_off).pack(side="left", padx=(8, 0))

        ttk.Label(right, text="实时状态", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(right, textvariable=self.status_var, style="Small.TLabel").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Label(right, textvariable=self.time_var, style="Small.TLabel").grid(row=2, column=0, sticky="w", pady=(4, 0))

        help_text = (
            f"默认：W{DEFAULT_WET} D{DEFAULT_DECAY} T{DEFAULT_TAIL} G{DEFAULT_GAIN} KD{DEFAULT_KILLDRY} SAFE{DEFAULT_SAFETY}。\n"
            "范围：湿声 0..1200，衰减 0..1200，持续时间 0..1200，增益 40..400。\n"
            "支持 Kill Dry 与防爆音保护；建议防爆音保持开启。\n"
            "右侧已显示自适应参数（gate/norm/mod/wash 与 cur->tgt）。\n"
            "当前算法：对应你最新工作区算法。\n"
            "稳定算法：上一版稳定基线，可快速 A/B。"
        )
        ttk.Label(right, text=help_text, style="Small.TLabel", wraplength=760, justify="left").grid(
            row=3, column=0, sticky="w", pady=(12, 0)
        )

        algo_state = ttk.Frame(right, style="Panel.TFrame")
        algo_state.grid(row=4, column=0, sticky="we", pady=(10, 0))
        algo_state.columnconfigure(0, weight=1)
        ttk.Label(algo_state, text="算法状态可视化", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(algo_state, textvariable=self.algo_current_var, style="Small.TLabel").grid(
            row=1, column=0, sticky="w", pady=(4, 0)
        )
        ttk.Label(algo_state, textvariable=self.algo_stable_var, style="Small.TLabel").grid(
            row=2, column=0, sticky="w", pady=(2, 0)
        )
        ttk.Label(algo_state, textvariable=self.proc_status_var, style="Small.TLabel", wraplength=760, justify="left").grid(
            row=3, column=0, sticky="w", pady=(2, 0)
        )
        ttk.Label(algo_state, textvariable=self.proc_adapt_var, style="Small.TLabel", wraplength=760, justify="left").grid(
            row=4, column=0, sticky="w", pady=(2, 0)
        )
        ttk.Label(algo_state, textvariable=self.proc_switch_var, style="Small.TLabel", wraplength=760, justify="left").grid(
            row=5, column=0, sticky="w", pady=(2, 0)
        )
        ttk.Label(algo_state, textvariable=self.proc_sat_var, style="Small.TLabel").grid(
            row=6, column=0, sticky="w", pady=(2, 0)
        )

        metric_state = ttk.Frame(right, style="Panel.TFrame")
        metric_state.grid(row=5, column=0, sticky="we", pady=(8, 0))
        metric_state.columnconfigure(1, weight=1)
        self._build_metric_row(metric_state, 0, "输出峰值", "peak")
        self._build_metric_row(metric_state, 1, "输出RMS", "rms")
        self._build_metric_row(metric_state, 2, "湿声驱动", "wet")
        self._build_metric_row(metric_state, 3, "反馈强度", "fb")
        self._build_metric_row(metric_state, 4, "尾音缩放", "tail")
        self._build_metric_row(metric_state, 5, "静音门限", "gate")
        self._build_metric_row(metric_state, 6, "归一化", "norm")
        self._build_metric_row(metric_state, 7, "调制深度", "mod")

        self.log = tk.Text(
            right,
            height=14,
            bg="#0b1220",
            fg="#cbd5e1",
            relief="flat",
            font=("Consolas", 10),
            padx=8,
            pady=8,
            wrap="word",
        )
        self.log.grid(row=9, column=0, sticky="nsew", pady=(12, 0))
        self.log.configure(state="disabled")

        self.refresh_devices()
        self.on_loop_changed()
        self.on_slider()

    def _build_metric_row(self, parent, row: int, label: str, key: str):
        ttk.Label(parent, text=label, style="Small.TLabel").grid(row=row, column=0, sticky="w", pady=(2, 0))
        ttk.Progressbar(
            parent,
            orient="horizontal",
            mode="determinate",
            maximum=100.0,
            variable=self.metric_vars[key],
            style="State.Horizontal.TProgressbar",
        ).grid(row=row, column=1, sticky="we", padx=(8, 8), pady=(2, 0))
        ttk.Label(parent, textvariable=self.metric_text_vars[key], style="Small.TLabel").grid(
            row=row, column=2, sticky="e", pady=(2, 0)
        )

    def _set_metric(self, key: str, value: float | None, lo: float, hi: float) -> None:
        if value is None:
            self.metric_vars[key].set(0.0)
            self.metric_text_vars[key].set("--")
            return
        v = float(value)
        if hi <= lo:
            pct = 0.0
        else:
            pct = (v - lo) * 100.0 / (hi - lo)
        if pct < 0.0:
            pct = 0.0
        elif pct > 100.0:
            pct = 100.0
        self.metric_vars[key].set(pct)
        self.metric_text_vars[key].set(f"{v:.3f}")

    def _format_switch_status(self, switches: dict[str, bool]) -> str:
        off = [FX_SWITCH_LABELS.get(k, k) for k in FX_SWITCH_KEYS if not bool(switches.get(k, True))]
        if off:
            return f"模块开关: 已关闭 {', '.join(off)}"
        return "模块开关: 全部开启"

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"{time.strftime('%H:%M:%S')} {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def refresh_devices(self):
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        values = [DEFAULT_OUTPUT_LABEL]
        self.device_map = {DEFAULT_OUTPUT_LABEL: None}
        for idx, dev in enumerate(devices):
            if int(dev.get("max_output_channels", 0)) <= 0:
                continue
            api = hostapis[int(dev["hostapi"])]["name"]
            label = f"{idx}: {dev['name']} ({api})"
            values.append(label)
            self.device_map[label] = idx
        self.device_combo["values"] = values
        if self.device_var.get() not in self.device_map:
            self.device_var.set(DEFAULT_OUTPUT_LABEL)

    def on_device_selected(self, _evt=None):
        label = self.device_var.get()
        try:
            self.engine.set_output_device(self.device_map.get(label))
            self.status_var.set(f"输出设备：{label}")
            self.append_log(f"输出设备已切换 -> {label}")
        except Exception as e:
            messagebox.showerror("输出设备错误", str(e))

    def pick_file(self):
        p = filedialog.askopenfilename(
            title="选择 WAV 文件",
            filetypes=[("WAV", "*.wav"), ("所有文件", "*.*")],
        )
        if p:
            self.wav_var.set(p)
            self.load_file(Path(p))

    def load_from_entry(self):
        p = Path(self.wav_var.get().strip())
        self.load_file(p)

    def load_file(self, path: Path):
        try:
            if not path.exists():
                raise RuntimeError(f"未找到 WAV: {path}")
            n, sr = self.engine.load_wav(path)
            dur = n / float(sr)
            self.status_var.set(f"已加载 {path.name}")
            self.time_var.set(f"00:00 / {format_seconds(dur)}")
            self.append_log(f"已加载 {path} | {sr} Hz | {dur:.2f}s")
        except Exception as e:
            messagebox.showerror("加载失败", str(e))

    def play(self):
        try:
            if not self.engine.has_audio():
                p = self.wav_var.get().strip()
                if not p:
                    raise RuntimeError("请先选择 WAV 文件")
                self.load_file(Path(p))
                if not self.engine.has_audio():
                    return
            self.engine.play()
            self.status_var.set("播放中")
        except Exception as e:
            messagebox.showerror("播放失败", str(e))

    def pause(self):
        self.engine.pause()
        self.status_var.set("已暂停")

    def stop(self):
        self.engine.stop()
        self.status_var.set("已停止")

    def on_loop_changed(self):
        self.engine.set_loop(bool(self.loop_var.get()))

    def on_algo_changed(self):
        algo = self.algo_var.get()
        self.engine.set_algo(algo)
        self.append_log(f"算法已切换 -> {algo}")

    def on_fx_switch_changed(self):
        switches = {k: bool(int(v.get())) for k, v in self.fx_switch_vars.items()}
        self.engine.set_switches(switches)
        self.proc_switch_var.set(self._format_switch_status(switches))
        off = [FX_SWITCH_LABELS.get(k, k) for k, en in switches.items() if not en]
        if off:
            self.append_log(f"模块开关更新 -> 关闭: {', '.join(off)}")
        else:
            self.append_log("模块开关更新 -> 全部开启")

    def fx_all_on(self):
        for v in self.fx_switch_vars.values():
            v.set(1)
        self.on_fx_switch_changed()

    def fx_all_off(self):
        for v in self.fx_switch_vars.values():
            v.set(0)
        self.on_fx_switch_changed()

    def on_slider(self, _evt=None):
        wet = int(self.wet_var.get())
        decay = int(self.decay_var.get())
        tail = int(self.tail_var.get())
        gain = int(self.gain_var.get())
        killdry = 1 if int(self.killdry_var.get()) else 0
        safety = 1 if int(self.safety_var.get()) else 0
        self.wet_lbl.config(text=f"湿声 {wet} (0..1200)")
        self.decay_lbl.config(text=f"衰减 {decay} (0..1200)")
        self.tail_lbl.config(text=f"持续时间 {tail} (0..1200)")
        self.gain_lbl.config(text=f"增益 {gain}% (40..400) | KD {killdry} SAFE {safety}")
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
        self.apply_job = self.root.after(50, self.apply_params)

    def apply_params(self):
        self.apply_job = None
        wet = int(self.wet_var.get())
        decay = int(self.decay_var.get())
        tail = int(self.tail_var.get())
        gain = int(self.gain_var.get())
        killdry = 1 if int(self.killdry_var.get()) else 0
        safety = 1 if int(self.safety_var.get()) else 0
        self.engine.set_params(wet, decay, tail, gain, killdry, safety)

    def apply_preset(self, wet: int, decay: int, tail: int, gain: int, killdry: int = 0):
        self.wet_var.set(clamp(wet, 0, MAX_WET_DECAY))
        self.decay_var.set(clamp(decay, 0, MAX_WET_DECAY))
        self.tail_var.set(clamp(tail, 0, MAX_TAIL))
        self.gain_var.set(clamp(gain, MIN_GAIN, MAX_GAIN))
        self.killdry_var.set(1 if int(killdry) else 0)
        self.safety_var.set(1)
        self.on_slider()
        self.append_log(f"预设 -> W{wet} D{decay} T{tail} G{gain} KD{1 if int(killdry) else 0} SAFE1")

    def poll_state(self):
        st = self.engine.state()
        n = int(st["samples"])
        sr = int(st["sample_rate"])
        pos = int(st["position"])
        dur = (n / float(sr)) if (n > 0 and sr > 0) else 0.0
        now = (pos / float(sr)) if sr > 0 else 0.0
        self.time_var.set(f"{format_seconds(now)} / {format_seconds(dur)}")
        if str(st["status"]).startswith("音频状态:"):
            self.status_var.set(str(st["status"]))

        algo = str(st.get("algo", "current"))
        cur_gain = int(st.get("algo_current_gain", 0))
        stb_gain = int(st.get("algo_stable_gain", 0))
        backend = str(st.get("current_backend", "unknown"))
        backend_error = str(st.get("current_backend_error", ""))
        current_note = f"后端 {backend}"
        if backend_error:
            current_note += " (fallback)"
        self.algo_current_var.set(
            f"{'●' if algo == 'current' else '○'} 当前算法(工作区) | 应用增益 {cur_gain}% | 范围 40..400 | {current_note}"
        )
        self.algo_stable_var.set(
            f"{'●' if algo == 'stable' else '○'} 稳定算法(基线) | 应用增益 {stb_gain}% | 范围 40..200"
        )

        proc = st.get("proc", {}) or {}
        wet_pct = proc.get("wet_pct")
        decay_pct = proc.get("decay_pct")
        tail_pct = proc.get("tail_pct")
        gain_pct = proc.get("gain_pct")
        killdry = proc.get("killdry")
        wash = proc.get("wash")
        wet_cur = proc.get("wet_cur")
        wet_tgt = proc.get("wet_tgt")
        fb_cur = proc.get("fb_cur")
        fb_tgt = proc.get("fb_tgt")
        tail_cur = proc.get("tail_cur")
        tail_tgt = proc.get("tail_tgt")
        gain_cur = proc.get("gain_cur")
        gain_tgt = proc.get("gain_tgt")
        gate_cur = proc.get("noise_gate")
        norm_cur = proc.get("norm_cur")
        norm_tgt = proc.get("norm_tgt")
        mod_cur = proc.get("mod_scale_cur")
        mod_tgt = proc.get("mod_scale_tgt")
        kd_cur = proc.get("killdry_cur")
        kd_tgt = proc.get("killdry_tgt")
        switches = normalize_fx_switches(proc.get("switches"))
        for k in FX_SWITCH_KEYS:
            v = 1 if switches.get(k, True) else 0
            if self.fx_switch_vars[k].get() != v:
                self.fx_switch_vars[k].set(v)
        self.proc_switch_var.set(self._format_switch_status(switches))
        sat = int(proc.get("sat_count", 0))
        clip = int(st.get("clip_count", 0))
        wet_txt = "--" if wet_cur is None else f"{float(wet_cur):.3f}"
        fb_txt = "--" if fb_cur is None else f"{float(fb_cur):.3f}"
        tail_txt = "--" if tail_cur is None else f"{float(tail_cur):.3f}"
        gain_txt = "--" if gain_cur is None else f"{float(gain_cur):.3f}"
        wash_txt = "--" if wash is None else f"{float(wash):.3f}"
        cfg_txt = (
            f"cfg W{wet_pct if wet_pct is not None else '--'} "
            f"D{decay_pct if decay_pct is not None else '--'} "
            f"T{tail_pct if tail_pct is not None else '--'} "
            f"G{gain_pct if gain_pct is not None else '--'} "
            f"KD{killdry if killdry is not None else '--'}"
        )
        self.proc_status_var.set(
            f"{cfg_txt} | 运行态 wet={wet_txt} fb={fb_txt} tail={tail_txt} gain={gain_txt} wash={wash_txt}"
        )
        self.proc_adapt_var.set(
            "自适应: "
            f"gate={('--' if gate_cur is None else f'{float(gate_cur):.3f}')} | "
            f"norm={('--' if norm_cur is None else f'{float(norm_cur):.3f}')}→"
            f"{('--' if norm_tgt is None else f'{float(norm_tgt):.3f}')} | "
            f"mod={('--' if mod_cur is None else f'{float(mod_cur):.3f}')}→"
            f"{('--' if mod_tgt is None else f'{float(mod_tgt):.3f}')} | "
            f"wet/fb/tail={('--' if wet_cur is None else f'{float(wet_cur):.3f}')}→"
            f"{('--' if wet_tgt is None else f'{float(wet_tgt):.3f}')}/"
            f"{('--' if fb_cur is None else f'{float(fb_cur):.3f}')}→"
            f"{('--' if fb_tgt is None else f'{float(fb_tgt):.3f}')}/"
            f"{('--' if tail_cur is None else f'{float(tail_cur):.3f}')}→"
            f"{('--' if tail_tgt is None else f'{float(tail_tgt):.3f}')} | "
            f"kd={('--' if kd_cur is None else f'{float(kd_cur):.3f}')}→"
            f"{('--' if kd_tgt is None else f'{float(kd_tgt):.3f}')}"
        )
        self.proc_sat_var.set(f"SAT {sat} | CLIP {clip}")

        self._set_metric("peak", st.get("meter_peak"), 0.0, 1.0)
        self._set_metric("rms", st.get("meter_rms"), 0.0, 1.0)
        self._set_metric("wet", wet_cur, 0.0, 2.8)
        self._set_metric("fb", fb_cur, 0.35, 1.0)
        self._set_metric("tail", tail_cur, 0.30, 1.8)
        self._set_metric("gate", gate_cur, 0.0, 1.0)
        self._set_metric("norm", norm_cur, 0.7, 2.2)
        self._set_metric("mod", mod_cur, 0.1, 1.0)

        self.ui_poll_job = self.root.after(120, self.poll_state)

    def on_close(self):
        if self.ui_poll_job is not None:
            self.root.after_cancel(self.ui_poll_job)
            self.ui_poll_job = None
        if self.apply_job is not None:
            self.root.after_cancel(self.apply_job)
            self.apply_job = None
        self.engine.close()
        self.root.destroy()


def main():
    ap = argparse.ArgumentParser(description="实时桌面混响仿真 GUI")
    ap.add_argument("--wav", type=Path, default=None, help="可选：启动时自动加载 WAV")
    ap.add_argument("--wet", type=int, default=DEFAULT_WET, help="湿声 0..1200")
    ap.add_argument("--decay", type=int, default=DEFAULT_DECAY, help="衰减 0..1200")
    ap.add_argument("--tail", type=int, default=DEFAULT_TAIL, help="持续时间 0..1200")
    ap.add_argument("--gain", type=int, default=DEFAULT_GAIN, help="增益 40..400")
    ap.add_argument("--killdry", type=int, default=DEFAULT_KILLDRY, help="0/1 仅保留混响")
    ap.add_argument("--safety", type=int, default=DEFAULT_SAFETY, help="0/1 防爆音保护")
    ap.add_argument(
        "--algo",
        type=str,
        default=DEFAULT_ALGO,
        choices=["current", "stable"],
        help="初始算法",
    )
    args = ap.parse_args()

    root = tk.Tk()
    App(
        root,
        wav=args.wav,
        wet=clamp(args.wet, 0, MAX_WET_DECAY),
        decay=clamp(args.decay, 0, MAX_WET_DECAY),
        tail=clamp(args.tail, 0, MAX_TAIL),
        gain=clamp(args.gain, MIN_GAIN, MAX_GAIN),
        killdry=1 if int(args.killdry) else 0,
        safety=1 if int(args.safety) else 0,
        algo=args.algo,
    )
    root.mainloop()


if __name__ == "__main__":
    main()
