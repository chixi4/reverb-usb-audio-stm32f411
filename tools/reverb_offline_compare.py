#!/usr/bin/env python3
import argparse
import math
import os
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
try:
    from reverb_native import create_firmware_current_processor
except Exception:
    create_firmware_current_processor = None


Q15_TO_F = 1.0 / 32768.0
F_TO_Q15 = 32767.0

FX_SWITCH_KEYS = (
    "input_dc",
    "predelay",
    "early",
    "diffuser",
    "modulation",
    "feedback",
    "tone",
    "output_dc",
    "noise_gate",
    "adaptive_norm",
    "washout",
    "limiter",
)

FX_SWITCH_DEFAULTS = {
    "input_dc": 0,
    "predelay": 0,
    "early": 1,
    "diffuser": 1,
    "modulation": 0,
    "feedback": 0,
    "tone": 1,
    "output_dc": 0,
    "noise_gate": 0,
    "adaptive_norm": 0,
    "washout": 0,
    "limiter": 0,
}


def normalize_fx_switches(src: dict | None) -> dict[str, bool]:
    out = {k: bool(FX_SWITCH_DEFAULTS.get(k, 1)) for k in FX_SWITCH_KEYS}
    if not src:
        return out
    for k in FX_SWITCH_KEYS:
        if k in src:
            out[k] = bool(src[k])
    return out


def clamp(v: int, lo: int, hi: int) -> int:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def i16_sat(x: int) -> int:
    if x > 32767:
        return 32767
    if x < -32768:
        return -32768
    return x


def read_wav_mono_i16(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        sr = w.getframerate()
        sw = w.getsampwidth()
        n = w.getnframes()
        if sw != 2:
            raise RuntimeError(f"Only 16-bit PCM WAV is supported, got sampwidth={sw}")
        raw = w.readframes(n)
    data = np.frombuffer(raw, dtype="<i2")
    if ch > 1:
        data = data.reshape(-1, ch).astype(np.int32)
        mono = np.round(data.mean(axis=1)).astype(np.int16)
    else:
        mono = data.astype(np.int16)
    return mono, sr


def write_wav_mono_i16(path: Path, x: np.ndarray, sr: int) -> None:
    x = np.asarray(x, dtype=np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(x.astype("<i2").tobytes())


@dataclass
class Metrics:
    peak: int
    rms: float
    clip_count: int
    sat_count: int
    dc: float
    zcr: float
    hf_ratio: float


def compute_metrics(x_i16: np.ndarray, sat_count: int, sr: int) -> Metrics:
    x = x_i16.astype(np.float64) / 32768.0
    peak = int(np.max(np.abs(x_i16)))
    rms = float(np.sqrt(np.mean(x * x) + 1e-18))
    clip_count = int(np.sum(np.abs(x_i16) >= 32767))
    dc = float(np.mean(x))
    sgn = np.signbit(x)
    zc = np.count_nonzero(sgn[1:] != sgn[:-1])
    zcr = float(zc / max(1, len(x) - 1))

    # Spectrum roughness indicator: energy above 6kHz / full-band energy.
    nfft = min(len(x), 65536)
    if nfft < 1024:
        hf_ratio = 0.0
    else:
        seg = x[:nfft]
        win = np.hanning(nfft)
        sp = np.fft.rfft(seg * win)
        p = (sp.real * sp.real) + (sp.imag * sp.imag)
        f = np.fft.rfftfreq(nfft, 1.0 / sr)
        total = float(np.sum(p) + 1e-18)
        hf = float(np.sum(p[f >= 6000.0]))
        hf_ratio = hf / total

    return Metrics(
        peak=peak,
        rms=rms,
        clip_count=clip_count,
        sat_count=int(sat_count),
        dc=dc,
        zcr=zcr,
        hf_ratio=hf_ratio,
    )


class StableReverbSim:
    # HEAD baseline (previous stable algorithm)
    PRE_MAX = 2048
    EARLY_MAX = 1536
    NUM_DIFF = 4
    NUM_TANK = 4
    DIFF_LENS = (149, 211, 307, 421)
    TANK_LENS = (1783, 1999, 2239, 2477)
    DIFF_GAINS = (0.70, 0.66, 0.62, 0.58)
    MOD_DEPTH = (2, 3, 4, 5)
    LFO_RATES = (0.11, 0.14, 0.18, 0.23)
    EARLY_TAPS = (31, 79, 149, 211, 331, 421)
    EARLY_GAINS = (0.21, 0.17, 0.13, 0.10, 0.07, 0.05)

    SLEW_WET = 0.0012
    SLEW_FB = 0.00025
    SLEW_DAMP = 0.00025
    SLEW_GAIN = 0.0010
    SLEW_TAIL = 0.00025
    SLEW_KDRY = 0.00150
    INPUT_DRIVE = 0.58
    WET_MAX = 0.95
    DCBLOCK_A = 0.9955
    TONE_LP_A = 0.18
    DENORM_EPS = 1.0e-12
    MAX_WET = 1200
    MAX_DECAY = 1200
    MAX_TAIL = 1200

    def __init__(
        self,
        sr: int,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ):
        self.sr = sr if sr > 0 else 48000
        self.predelay = np.zeros(self.PRE_MAX, dtype=np.int16)
        self.early = np.zeros(self.EARLY_MAX, dtype=np.int16)
        self.diff = [np.zeros(n, dtype=np.int16) for n in self.DIFF_LENS]
        self.tank = [np.zeros(n, dtype=np.int16) for n in self.TANK_LENS]
        self.diff_idx = [0] * self.NUM_DIFF
        self.tank_idx = [0] * self.NUM_TANK
        self.tank_lp = [0.0] * self.NUM_TANK
        self.tank_hp_x = [0.0] * self.NUM_TANK
        self.tank_hp_y = [0.0] * self.NUM_TANK
        self.lfo_phase = [0] * self.NUM_TANK
        self.lfo_inc = [0] * self.NUM_TANK
        self.predelay_len = self.PRE_MAX
        self.predelay_idx = 0
        self.early_idx = 0
        self.in_hp_x = 0.0
        self.in_hp_y = 0.0
        self.out_hp_x = 0.0
        self.out_hp_y = 0.0
        self.tone_lp = 0.0
        self.sat_count = 0

        self.wet_pct = 0
        self.decay_pct = 0
        self.gain_pct = 100
        self.tail_pct = 100
        self.wet_cur = 0.0
        self.wet_tgt = 0.0
        self.fb_cur = 0.45
        self.fb_tgt = 0.45
        self.damp_cur = 0.30
        self.damp_tgt = 0.30
        self.gain_cur = 1.0
        self.gain_tgt = 1.0
        self.tail_cur = 1.0
        self.tail_tgt = 1.0
        self.killdry = 0
        self.safety = 1
        self.killdry_cur = 0.0
        self.killdry_tgt = 0.0
        self.fx_switches = normalize_fx_switches(None)
        self.inited = False

        self.init(sr, wet, decay, gain, tail, killdry, safety)

    def set_switches(self, switches: dict | None) -> None:
        prev_feedback = bool(self.fx_switches.get("feedback", False))
        self.fx_switches = normalize_fx_switches(switches)
        new_feedback = bool(self.fx_switches.get("feedback", False))
        if prev_feedback and (not new_feedback):
            # Match firmware behavior when REVERB_FX_FEEDBACK is turned off:
            # clear feedback-state memories to avoid stale-state residue.
            self.tank_lp = [0.0] * self.NUM_TANK
            self.tank_hp_x = [0.0] * self.NUM_TANK
            self.tank_hp_y = [0.0] * self.NUM_TANK

    def _fx(self, key: str) -> bool:
        return bool(self.fx_switches.get(key, True))

    def _absf(self, x: float) -> float:
        return x if x >= 0.0 else -x

    def _soft_ceiling(self, x: float, ceiling: float, knee: float) -> float:
        a = self._absf(x)
        if a <= ceiling:
            return x
        sign = 1.0 if x >= 0.0 else -1.0
        head = 1.0 - ceiling
        if head < 0.02:
            head = 0.02
        if knee < 0.04:
            knee = 0.04
        over = a - ceiling
        comp = head * (over / (over + knee))
        y = ceiling + comp
        if y > 1.0:
            y = 1.0
        return sign * y

    def _zap_denorm(self, x: float) -> float:
        if -self.DENORM_EPS < x < self.DENORM_EPS:
            return 0.0
        return x

    def _soft_sat(self, x: float) -> float:
        a = self._absf(x)
        return x / (1.0 + 0.5 * a)

    def _sat16_from_float(self, x: float) -> int:
        y = x * F_TO_Q15
        if y > 32767.0:
            self.sat_count += 1
            return 32767
        if y < -32768.0:
            self.sat_count += 1
            return -32768
        y = y + 0.5 if y >= 0.0 else y - 0.5
        return int(y)

    def _q15_to_float(self, x: int) -> float:
        return float(x) * Q15_TO_F

    def _dc_block(self, x: float, x1: float, y1: float) -> tuple[float, float, float]:
        y = x - x1 + (self.DCBLOCK_A * y1)
        y = self._zap_denorm(y)
        return y, x, y

    def _map_wet(self, pct: int) -> float:
        x = float(pct) * 0.01
        smooth = x * x * (3.0 - (2.0 * x))
        return self.WET_MAX * smooth

    def _map_feedback(self, pct: int) -> float:
        x = float(pct) * 0.01
        x2 = x * x
        x3 = x2 * x
        return 0.42 + (0.50 * (0.45 * x2 + 0.55 * x3))

    def _map_damp(self, pct: int) -> float:
        x = float(pct) * 0.01
        return 0.40 - (0.18 * x)

    def _map_gain(self, pct: int) -> float:
        return float(pct) * 0.01

    def _map_tail(self, pct: int) -> float:
        pct = clamp(pct, 0, self.MAX_TAIL)
        if pct <= 100:
            x = float(pct) * 0.01
            return 0.35 + (0.65 * x)
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return 1.00 + (0.25 * x * x)
        x = float(pct - 200) / float(self.MAX_TAIL - 200)
        return 1.25 + (0.45 * x * x)

    def _map_washout(self, wet: int, decay: int, tail: int) -> float:
        w = 0.0
        d = 0.0
        t = 0.0
        if wet > 450:
            den = float(self.MAX_WET - 450)
            if den < 1.0:
                den = 1.0
            w = float(wet - 450) / den
        if decay > 500:
            den = float(self.MAX_DECAY - 500)
            if den < 1.0:
                den = 1.0
            d = float(decay - 500) / den
        if tail > 500:
            den = float(self.MAX_TAIL - 500)
            if den < 1.0:
                den = 1.0
            t = float(tail - 500) / den
        w = min(max(w, 0.0), 1.0)
        d = min(max(d, 0.0), 1.0)
        t = min(max(t, 0.0), 1.0)
        x = (0.60 * w) + (0.25 * d) + (0.15 * t)
        if x > 1.0:
            x = 1.0
        return x * x

    def _slew(self, cur: float, tgt: float, amount: float) -> float:
        return cur + ((tgt - cur) * amount)

    def _allpass(self, line: int, x: float, g: float) -> float:
        buf = self.diff[line]
        i = self.diff_idx[line]
        d = self._q15_to_float(int(buf[i]))
        v = x + (g * d)
        y = d - (g * v)
        buf[i] = np.int16(i16_sat(self._sat16_from_float(self._soft_sat(v))))
        i += 1
        if i >= len(buf):
            i = 0
        self.diff_idx[line] = i
        return y

    def _tank_read(self, line: int) -> float:
        buf = self.tank[line]
        ln = len(buf)
        w = self.tank_idx[line]

        self.lfo_phase[line] = (self.lfo_phase[line] + self.lfo_inc[line]) & 0xFFFFFFFF
        p = (self.lfo_phase[line] >> 16) & 0xFFFF
        mod = 0
        if self._fx("modulation"):
            if p < 32768:
                tri = (p * 2) - 32768
            else:
                tri = 98303 - (p * 2)
            mod = (tri * self.MOD_DEPTH[line]) >> 15
        ridx = w + mod
        while ridx < 0:
            ridx += ln
        while ridx >= ln:
            ridx -= ln
        return self._q15_to_float(int(buf[ridx]))

    def _tank_write(self, line: int, x: float) -> None:
        buf = self.tank[line]
        w = self.tank_idx[line]
        buf[w] = np.int16(i16_sat(self._sat16_from_float(self._soft_sat(x))))
        w += 1
        if w >= len(buf):
            w = 0
        self.tank_idx[line] = w

    def reset(self) -> None:
        self.predelay.fill(0)
        self.early.fill(0)
        for b in self.diff:
            b.fill(0)
        for b in self.tank:
            b.fill(0)
        self.diff_idx = [0] * self.NUM_DIFF
        self.tank_idx = [0] * self.NUM_TANK
        self.tank_lp = [0.0] * self.NUM_TANK
        self.tank_hp_x = [0.0] * self.NUM_TANK
        self.tank_hp_y = [0.0] * self.NUM_TANK
        self.predelay_idx = 0
        self.early_idx = 0
        self.in_hp_x = 0.0
        self.in_hp_y = 0.0
        self.out_hp_x = 0.0
        self.out_hp_y = 0.0
        self.tone_lp = 0.0
        self.sat_count = 0
        self.lfo_phase = [0x12345678, 0x34567812, 0x56781234, 0x78123456]

    def init(
        self,
        sr: int,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ) -> None:
        pre = int((sr * 22) / 1000)
        pre = clamp(pre, 96, self.PRE_MAX)
        self.predelay_len = pre

        self.wet_pct = clamp(wet, 0, 100)
        self.decay_pct = clamp(decay, 0, 100)
        self.gain_pct = clamp(gain, 40, 200)
        self.tail_pct = clamp(tail, 0, self.MAX_TAIL)
        self.killdry = 1 if int(killdry) else 0
        self.safety = 1 if int(safety) else 0

        self.wet_tgt = self._map_wet(self.wet_pct)
        self.fb_tgt = self._map_feedback(self.decay_pct)
        self.damp_tgt = self._map_damp(self.decay_pct)
        self.gain_tgt = self._map_gain(self.gain_pct)
        self.tail_tgt = self._map_tail(self.tail_pct)
        self.killdry_tgt = 1.0 if self.killdry else 0.0
        self.wet_cur = self.wet_tgt
        self.fb_cur = self.fb_tgt
        self.damp_cur = self.damp_tgt
        self.gain_cur = self.gain_tgt
        self.tail_cur = self.tail_tgt
        self.killdry_cur = self.killdry_tgt

        sr = sr if sr > 0 else 48000
        for i in range(self.NUM_TANK):
            inc = (self.LFO_RATES[i] * 4294967296.0) / float(sr)
            if inc < 1.0:
                inc = 1.0
            self.lfo_inc[i] = int(inc)

        self.reset()
        self.inited = True

    def set_params(
        self,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ) -> None:
        self.wet_pct = clamp(wet, 0, 100)
        self.decay_pct = clamp(decay, 0, 100)
        self.gain_pct = clamp(gain, 40, 200)
        self.tail_pct = clamp(tail, 0, self.MAX_TAIL)
        self.killdry = 1 if int(killdry) else 0
        self.safety = 1 if int(safety) else 0
        self.wet_tgt = self._map_wet(self.wet_pct)
        self.fb_tgt = self._map_feedback(self.decay_pct)
        self.damp_tgt = self._map_damp(self.decay_pct)
        self.gain_tgt = self._map_gain(self.gain_pct)
        self.tail_tgt = self._map_tail(self.tail_pct)
        self.killdry_tgt = 1.0 if self.killdry else 0.0

    def process_sample(self, x_i16: int) -> int:
        if not self.inited:
            return int(x_i16)

        self.wet_cur = self._slew(self.wet_cur, self.wet_tgt, self.SLEW_WET)
        self.fb_cur = self._slew(self.fb_cur, self.fb_tgt, self.SLEW_FB)
        self.damp_cur = self._slew(self.damp_cur, self.damp_tgt, self.SLEW_DAMP)
        self.gain_cur = self._slew(self.gain_cur, self.gain_tgt, self.SLEW_GAIN)
        self.tail_cur = self._slew(self.tail_cur, self.tail_tgt, self.SLEW_TAIL)
        self.killdry_cur = self._slew(self.killdry_cur, self.killdry_tgt, self.SLEW_KDRY)

        dry = self._q15_to_float(int(x_i16))
        if self._fx("input_dc"):
            y, self.in_hp_x, self.in_hp_y = self._dc_block(dry, self.in_hp_x, self.in_hp_y)
            x = y * self.INPUT_DRIVE
        else:
            x = dry * self.INPUT_DRIVE

        if self._fx("predelay"):
            pre = self._q15_to_float(int(self.predelay[self.predelay_idx]))
            self.predelay[self.predelay_idx] = np.int16(i16_sat(self._sat16_from_float(x)))
            self.predelay_idx += 1
            if self.predelay_idx >= self.predelay_len:
                self.predelay_idx = 0
        else:
            pre = x

        if self._fx("early"):
            self.early[self.early_idx] = np.int16(i16_sat(self._sat16_from_float(pre)))
            early = 0.0
            for i in range(6):
                ridx = self.early_idx - self.EARLY_TAPS[i]
                while ridx < 0:
                    ridx += self.EARLY_MAX
                early += self.EARLY_GAINS[i] * self._q15_to_float(int(self.early[ridx]))
            self.early_idx += 1
            if self.early_idx >= self.EARLY_MAX:
                self.early_idx = 0
        else:
            early = 0.0

        excite = pre + (0.25 * early)
        if self._fx("diffuser"):
            for i in range(self.NUM_DIFF):
                excite = self._allpass(i, excite, self.DIFF_GAINS[i])

        yv = [0.0] * self.NUM_TANK
        s = 0.0
        for i in range(self.NUM_TANK):
            yv[i] = self._tank_read(i)
            s += yv[i]

        hh = 2.0 / float(self.NUM_TANK)
        for i in range(self.NUM_TANK):
            mix = (hh * s) - yv[i]
            lp = self.tank_lp[i] + (self.damp_cur * (mix - self.tank_lp[i]))
            self.tank_lp[i] = lp
            hp = lp - self.tank_hp_x[i] + (self.DCBLOCK_A * self.tank_hp_y[i])
            self.tank_hp_x[i] = lp
            self.tank_hp_y[i] = hp
            fb = 0.0
            if self._fx("feedback"):
                fb_gain = self.fb_cur * self.tail_cur
                if fb_gain > 0.992:
                    fb_gain = 0.992
                fb = hp * fb_gain
            in_tank = (excite if ((i & 1) == 0) else -excite) + (0.14 * early) + fb
            in_tank *= 0.82
            in_tank = self._zap_denorm(in_tank)
            self._tank_write(i, in_tank)

        late = (0.38 * yv[0]) - (0.30 * yv[1]) + (0.24 * yv[2]) - (0.20 * yv[3])
        wet_sig = late + (0.20 * early)
        if self._fx("tone"):
            self.tone_lp += self.TONE_LP_A * (wet_sig - self.tone_lp)
            self.tone_lp = self._zap_denorm(self.tone_lp)
            wet_tone = self.tone_lp
        else:
            wet_tone = wet_sig
        if self._fx("output_dc"):
            wet_post, self.out_hp_x, self.out_hp_y = self._dc_block(
                wet_tone, self.out_hp_x, self.out_hp_y
            )
        else:
            wet_post = wet_tone

        wet = self.wet_cur
        wet2 = wet * wet
        dry_mix = 1.0 - (0.58 * wet)
        wet_mix = wet * (1.0 + (0.95 * wet) + (0.45 * wet2))
        if self.killdry_cur > 0.0:
            kd = min(max(self.killdry_cur, 0.0), 1.0)
            dry_mix *= 1.0 - kd
            wet_mix *= 1.0 + (0.45 * kd)
        out = (dry_mix * dry) + (wet_mix * wet_post)
        out *= self.gain_cur

        if self._fx("limiter"):
            a = self._absf(out)
            out = out / (1.0 + (0.35 * a))
            if self.safety:
                safe_ceiling = 0.95 - (0.10 * min(max(self.killdry_cur, 0.0), 1.0))
                if safe_ceiling < 0.80:
                    safe_ceiling = 0.80
                if a > safe_ceiling:
                    sign = 1.0 if out >= 0.0 else -1.0
                    over = self._absf(out) - safe_ceiling
                    out = sign * (safe_ceiling + (over / (1.0 + (10.0 * over))))
        if out > 1.0:
            out = 1.0
        elif out < -1.0:
            out = -1.0
        return int(i16_sat(self._sat16_from_float(out)))


class CurrentReverbSim:
    # Current working-tree algorithm (tuned for realtime stability).
    PRE_MAX = 3072
    EARLY_MAX = 4096
    NUM_EARLY_TAPS = 6
    NUM_DIFF = 3
    NUM_TANK = 8
    PROC_TANKS = 4
    DIFF_LENS = (127, 191, 271)
    TANK_LENS = (997, 1061, 1153, 1277, 1429, 1601, 1867, 2137)
    DIFF_GAINS = (0.70, 0.64, 0.58)
    MOD_DEPTH = (1, 1, 2, 2, 3, 3, 2, 2)
    LFO_RATES = (0.03, 0.05, 0.07, 0.09, 0.11, 0.13, 0.15, 0.17)
    LATE_MIX = (0.28, -0.24, 0.22, -0.20, 0.18, -0.16, 0.14, -0.12)
    EARLY_TAPS = (13, 31, 61, 113, 199, 337)
    EARLY_GAINS = (0.21, 0.15, 0.11, 0.08, 0.06, 0.045)

    SLEW_WET = 0.0012
    SLEW_FB = 0.00025
    SLEW_DAMP = 0.00025
    SLEW_GAIN = 0.0010
    SLEW_TONE = 0.00040
    SLEW_TAIL = 0.00025
    SLEW_KDRY = 0.00150
    SLEW_MOD = 0.00030
    SLEW_GATE = 0.0200
    ENV_SLEW = 0.0010
    SLEW_NORM = 0.00005
    INPUT_DRIVE = 0.62
    BASE_WET_MAX = 0.95
    DCBLOCK_A = 0.9955
    FB_MAX = 0.994
    MAX_WET = 1200
    MAX_DECAY = 1200
    MAX_TAIL = 1200
    DENORM_EPS = 1.0e-12

    SILENCE_IN_THR = 0.0006
    SILENCE_WET_THR = 0.0012
    SILENCE_HOLD = 18000
    SILENCE_TANK_DRAIN = 0.90

    def __init__(
        self,
        sr: int,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ):
        self.sr = sr if sr > 0 else 48000
        self.predelay = np.zeros(self.PRE_MAX, dtype=np.int16)
        self.early = np.zeros(self.EARLY_MAX, dtype=np.int16)
        self.diff = [np.zeros(n, dtype=np.int16) for n in self.DIFF_LENS]
        self.tank = [np.zeros(n, dtype=np.int16) for n in self.TANK_LENS]
        self.diff_idx = [0] * self.NUM_DIFF
        self.tank_idx = [0] * self.NUM_TANK
        self.tank_lp = [0.0] * self.NUM_TANK
        self.tank_hp_x = [0.0] * self.NUM_TANK
        self.tank_hp_y = [0.0] * self.NUM_TANK
        self.lfo_phase = [0] * self.NUM_TANK
        self.lfo_inc = [0] * self.NUM_TANK
        self.predelay_len = self.PRE_MAX
        self.predelay_idx = 0
        self.early_idx = 0
        self.in_hp_x = 0.0
        self.in_hp_y = 0.0
        self.out_hp_x = 0.0
        self.out_hp_y = 0.0
        self.tone_lp = 0.0
        self.sat_count = 0

        self.wet_pct = 0
        self.decay_pct = 0
        self.gain_pct = 100
        self.tail_pct = 100
        self.wet_cur = 0.0
        self.wet_tgt = 0.0
        self.fb_cur = 0.45
        self.fb_tgt = 0.45
        self.damp_lo_cur = 0.16
        self.damp_lo_tgt = 0.16
        self.damp_hi_cur = 0.45
        self.damp_hi_tgt = 0.45
        self.tone_cur = 0.13
        self.tone_tgt = 0.13
        self.gain_cur = 1.0
        self.gain_tgt = 1.0
        self.tail_cur = 1.0
        self.tail_tgt = 1.0
        self.killdry = 0
        self.safety = 1
        self.killdry_cur = 0.0
        self.killdry_tgt = 0.0
        self.dry_env = 0.02
        self.wet_env = 0.02
        self.noise_gate = 1.0
        self.norm_cur = 1.0
        self.norm_tgt = 1.0
        self.mod_scale_cur = 1.0
        self.mod_scale_tgt = 1.0
        self.fx_switches = normalize_fx_switches(None)
        self.silence_count = 0
        self.inited = False

        self.init(sr, wet, decay, gain, tail, killdry, safety)

    def set_switches(self, switches: dict | None) -> None:
        self.fx_switches = normalize_fx_switches(switches)

    def _fx(self, key: str) -> bool:
        return bool(self.fx_switches.get(key, True))

    def _absf(self, x: float) -> float:
        return x if x >= 0.0 else -x

    def _soft_ceiling(self, x: float, ceiling: float, knee: float) -> float:
        a = self._absf(x)
        if a <= ceiling:
            return x
        sign = 1.0 if x >= 0.0 else -1.0
        head = 1.0 - ceiling
        if head < 0.02:
            head = 0.02
        if knee < 0.04:
            knee = 0.04
        over = a - ceiling
        comp = head * (over / (over + knee))
        y = ceiling + comp
        if y > 1.0:
            y = 1.0
        return sign * y

    def _zap_denorm(self, x: float) -> float:
        if -self.DENORM_EPS < x < self.DENORM_EPS:
            return 0.0
        return x

    def _sat16_from_float(self, x: float) -> int:
        y = x * F_TO_Q15
        if y > 32767.0:
            self.sat_count += 1
            return 32767
        if y < -32768.0:
            self.sat_count += 1
            return -32768
        y = y + 0.5 if y >= 0.0 else y - 0.5
        return int(y)

    def _q15_to_float(self, x: int) -> float:
        return float(x) * Q15_TO_F

    def _dc_block(self, x: float, x1: float, y1: float) -> tuple[float, float, float]:
        y = x - x1 + (self.DCBLOCK_A * y1)
        y = self._zap_denorm(y)
        return y, x, y

    def _map_wet(self, pct: int) -> float:
        if pct <= 100:
            x = float(pct) * 0.01
            smooth = x * x * (3.0 - (2.0 * x))
            return self.BASE_WET_MAX * smooth
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return self.BASE_WET_MAX + (0.50 * x * x)
        x = float(pct - 200) / float(self.MAX_WET - 200)
        return 1.45 + (1.20 * x * x)

    def _map_feedback(self, pct: int) -> float:
        if pct <= 100:
            x = float(pct) * 0.01
            x2 = x * x
            x3 = x2 * x
            return 0.42 + (0.50 * (0.45 * x2 + 0.55 * x3))
        if pct <= 200:
            x = float(pct - 100) * 0.01
            fb = 0.92 + (0.068 * x * x)
            return min(fb, self.FB_MAX)
        x = float(pct - 200) / float(self.MAX_DECAY - 200)
        fb = 0.988 + (0.006 * x * x)
        return min(fb, self.FB_MAX)

    def _map_damp_lo(self, pct: int) -> float:
        if pct <= 100:
            x = float(pct) * 0.01
            return 0.08 + (0.10 * x)
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return min(0.18 + (0.08 * x), 0.30)
        x = float(pct - 200) / float(self.MAX_DECAY - 200)
        return min(0.30 + (0.06 * x), 0.36)

    def _map_damp_hi(self, pct: int) -> float:
        if pct <= 100:
            x = float(pct) * 0.01
            return 0.24 + (0.30 * x)
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return min(0.54 + (0.28 * x), 0.88)
        x = float(pct - 200) / float(self.MAX_DECAY - 200)
        return min(0.88 + (0.06 * x), 0.94)

    def _map_tone(self, pct: int) -> float:
        if pct <= 100:
            x = float(pct) * 0.01
            return 0.16 - (0.05 * x)
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return max(0.11 - (0.03 * x), 0.06)
        x = float(pct - 200) / float(self.MAX_DECAY - 200)
        return max(0.08 - (0.03 * x), 0.05)

    def _map_gain(self, pct: int) -> float:
        return float(pct) * 0.01

    def _map_tail(self, pct: int) -> float:
        pct = clamp(pct, 0, self.MAX_TAIL)
        if pct <= 100:
            x = float(pct) * 0.01
            return 0.35 + (0.65 * x)
        if pct <= 200:
            x = float(pct - 100) * 0.01
            return 1.00 + (0.25 * x * x)
        x = float(pct - 200) / float(self.MAX_TAIL - 200)
        return 1.25 + (0.45 * x * x)

    def _map_washout(self, wet: int, decay: int, tail: int) -> float:
        w = 0.0
        d = 0.0
        t = 0.0
        if wet > 450:
            den = float(self.MAX_WET - 450)
            if den < 1.0:
                den = 1.0
            w = float(wet - 450) / den
        if decay > 500:
            den = float(self.MAX_DECAY - 500)
            if den < 1.0:
                den = 1.0
            d = float(decay - 500) / den
        if tail > 500:
            den = float(self.MAX_TAIL - 500)
            if den < 1.0:
                den = 1.0
            t = float(tail - 500) / den
        w = min(max(w, 0.0), 1.0)
        d = min(max(d, 0.0), 1.0)
        t = min(max(t, 0.0), 1.0)
        x = (0.60 * w) + (0.25 * d) + (0.15 * t)
        if x > 1.0:
            x = 1.0
        return x * x

    def _slew(self, cur: float, tgt: float, amount: float) -> float:
        return cur + ((tgt - cur) * amount)

    def _allpass(self, line: int, x: float, g: float) -> float:
        buf = self.diff[line]
        i = self.diff_idx[line]
        d = self._q15_to_float(int(buf[i]))
        v = x + (g * d)
        y = d - (g * v)
        buf[i] = np.int16(i16_sat(self._sat16_from_float(v)))
        i += 1
        if i >= len(buf):
            i = 0
        self.diff_idx[line] = i
        return y

    def _tank_read(self, line: int, modulation_enabled: bool) -> float:
        buf = self.tank[line]
        ln = len(buf)
        w = self.tank_idx[line]

        self.lfo_phase[line] = (self.lfo_phase[line] + self.lfo_inc[line]) & 0xFFFFFFFF
        mod = 0
        if modulation_enabled:
            p = (self.lfo_phase[line] >> 16) & 0xFFFF
            if p < 32768:
                tri = (p << 1) - 32768
            else:
                tri = 98303 - (p << 1)
            mod_scale = self.mod_scale_cur
            if mod_scale < 0.10:
                mod_scale = 0.10
            elif mod_scale > 1.00:
                mod_scale = 1.00
            mod = int((float(tri) * float(self.MOD_DEPTH[line]) * mod_scale) * Q15_TO_F)
        ridx = w + mod
        if ridx < 0:
            ridx += ln
        if ridx >= ln:
            ridx -= ln
        return self._q15_to_float(int(buf[ridx]))

    def _tank_write(self, line: int, x: float) -> None:
        buf = self.tank[line]
        w = self.tank_idx[line]
        buf[w] = np.int16(i16_sat(self._sat16_from_float(x)))
        w += 1
        if w >= len(buf):
            w = 0
        self.tank_idx[line] = w

    def reset(self) -> None:
        self.predelay.fill(0)
        self.early.fill(0)
        for b in self.diff:
            b.fill(0)
        for b in self.tank:
            b.fill(0)
        self.diff_idx = [0] * self.NUM_DIFF
        self.tank_idx = [0] * self.NUM_TANK
        self.tank_lp = [0.0] * self.NUM_TANK
        self.tank_hp_x = [0.0] * self.NUM_TANK
        self.tank_hp_y = [0.0] * self.NUM_TANK
        self.predelay_idx = 0
        self.early_idx = 0
        self.in_hp_x = 0.0
        self.in_hp_y = 0.0
        self.out_hp_x = 0.0
        self.out_hp_y = 0.0
        self.tone_lp = 0.0
        self.dry_env = 0.02
        self.wet_env = 0.02
        self.noise_gate = 1.0
        self.norm_cur = 1.0
        self.norm_tgt = 1.0
        self.mod_scale_cur = 1.0
        self.mod_scale_tgt = 1.0
        self.silence_count = 0
        self.sat_count = 0
        self.lfo_phase = [
            0x12345678,
            0x22334455,
            0x34561278,
            0x45672381,
            0x56783412,
            0x67894523,
            0x789A5634,
            0x89AB6745,
        ]

    def init(
        self,
        sr: int,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ) -> None:
        pre = int((sr * 26) / 1000)
        pre = clamp(pre, 96, self.PRE_MAX)
        self.predelay_len = pre

        self.wet_pct = clamp(wet, 0, self.MAX_WET)
        self.decay_pct = clamp(decay, 0, self.MAX_DECAY)
        self.gain_pct = clamp(gain, 40, 400)
        self.tail_pct = clamp(tail, 0, self.MAX_TAIL)
        self.killdry = 1 if int(killdry) else 0
        self.safety = 1 if int(safety) else 0

        self.wet_tgt = self._map_wet(self.wet_pct)
        self.fb_tgt = self._map_feedback(self.decay_pct)
        self.damp_lo_tgt = self._map_damp_lo(self.decay_pct)
        self.damp_hi_tgt = self._map_damp_hi(self.decay_pct)
        self.tone_tgt = self._map_tone(self.decay_pct)
        self.gain_tgt = self._map_gain(self.gain_pct)
        self.tail_tgt = self._map_tail(self.tail_pct)
        self.killdry_tgt = 1.0 if self.killdry else 0.0

        self.wet_cur = self.wet_tgt
        self.fb_cur = self.fb_tgt
        self.damp_lo_cur = self.damp_lo_tgt
        self.damp_hi_cur = self.damp_hi_tgt
        self.tone_cur = self.tone_tgt
        self.gain_cur = self.gain_tgt
        self.tail_cur = self.tail_tgt
        self.killdry_cur = self.killdry_tgt

        sr = sr if sr > 0 else 48000
        for i in range(self.NUM_TANK):
            inc = (self.LFO_RATES[i] * 4294967296.0) / float(sr)
            if inc < 1.0:
                inc = 1.0
            self.lfo_inc[i] = int(inc)

        self.reset()
        self.inited = True

    def set_params(
        self,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
    ) -> None:
        self.wet_pct = clamp(wet, 0, self.MAX_WET)
        self.decay_pct = clamp(decay, 0, self.MAX_DECAY)
        self.gain_pct = clamp(gain, 40, 400)
        self.tail_pct = clamp(tail, 0, self.MAX_TAIL)
        self.killdry = 1 if int(killdry) else 0
        self.safety = 1 if int(safety) else 0
        self.wet_tgt = self._map_wet(self.wet_pct)
        self.fb_tgt = self._map_feedback(self.decay_pct)
        self.damp_lo_tgt = self._map_damp_lo(self.decay_pct)
        self.damp_hi_tgt = self._map_damp_hi(self.decay_pct)
        self.tone_tgt = self._map_tone(self.decay_pct)
        self.gain_tgt = self._map_gain(self.gain_pct)
        self.tail_tgt = self._map_tail(self.tail_pct)
        self.killdry_tgt = 1.0 if self.killdry else 0.0

    def process_sample(self, x_i16: int) -> int:
        if not self.inited:
            return int(x_i16)

        fx_input_dc = bool(self.fx_switches.get("input_dc", True))
        fx_predelay = bool(self.fx_switches.get("predelay", True))
        fx_early = bool(self.fx_switches.get("early", True))
        fx_diffuser = bool(self.fx_switches.get("diffuser", True))
        fx_modulation = bool(self.fx_switches.get("modulation", True))
        fx_feedback = bool(self.fx_switches.get("feedback", True))
        fx_tone = bool(self.fx_switches.get("tone", True))
        fx_output_dc = bool(self.fx_switches.get("output_dc", True))
        fx_noise_gate = bool(self.fx_switches.get("noise_gate", True))
        fx_adaptive_norm = bool(self.fx_switches.get("adaptive_norm", True))
        fx_washout = bool(self.fx_switches.get("washout", True))
        fx_limiter = bool(self.fx_switches.get("limiter", True))

        self.wet_cur = self._slew(self.wet_cur, self.wet_tgt, self.SLEW_WET)
        self.fb_cur = self._slew(self.fb_cur, self.fb_tgt, self.SLEW_FB)
        self.damp_lo_cur = self._slew(self.damp_lo_cur, self.damp_lo_tgt, self.SLEW_DAMP)
        self.damp_hi_cur = self._slew(self.damp_hi_cur, self.damp_hi_tgt, self.SLEW_DAMP)
        self.tone_cur = self._slew(self.tone_cur, self.tone_tgt, self.SLEW_TONE)
        self.gain_cur = self._slew(self.gain_cur, self.gain_tgt, self.SLEW_GAIN)
        self.tail_cur = self._slew(self.tail_cur, self.tail_tgt, self.SLEW_TAIL)
        self.killdry_cur = self._slew(self.killdry_cur, self.killdry_tgt, self.SLEW_KDRY)

        decay_ext = 0.0
        wet_ext = 0.0
        tail_ext = 0.0
        if fx_feedback or fx_adaptive_norm:
            if self.decay_pct > 200:
                decay_ext = float(self.decay_pct - 200) / float(self.MAX_DECAY - 200)
                if decay_ext > 1.0:
                    decay_ext = 1.0
            wet_ext = (self.wet_cur - 1.45) / 1.20
            if wet_ext < 0.0:
                wet_ext = 0.0
            elif wet_ext > 1.0:
                wet_ext = 1.0
            if self.tail_pct > 100:
                tail_ext = float(self.tail_pct - 100) / float(self.MAX_TAIL - 100)
                if tail_ext > 1.0:
                    tail_ext = 1.0

        if fx_washout:
            wash = self._map_washout(self.wet_pct, self.decay_pct, self.tail_pct)
            if self.killdry:
                wash = wash + ((1.0 - wash) * 0.85)
                if wash > 1.0:
                    wash = 1.0
        else:
            wash = 0.0

        lf_damp = 0.08
        if fx_feedback:
            lf_damp = (0.34 * decay_ext) + (0.24 * wet_ext) + (0.18 * tail_ext)
            if self.killdry:
                lf_damp += 0.12 * wash
            else:
                lf_damp -= 0.10 * wash
            if lf_damp < 0.08:
                lf_damp = 0.08
            if lf_damp > 0.68:
                lf_damp = 0.68

        if fx_modulation:
            self.mod_scale_tgt = 1.0 - (0.70 * wash)
            if self.killdry:
                self.mod_scale_tgt -= 0.20
            if self.mod_scale_tgt < 0.10:
                self.mod_scale_tgt = 0.10
            elif self.mod_scale_tgt > 1.0:
                self.mod_scale_tgt = 1.0
            self.mod_scale_cur = self._slew(self.mod_scale_cur, self.mod_scale_tgt, self.SLEW_MOD)
        else:
            self.mod_scale_tgt = 0.0
            self.mod_scale_cur = 0.0

        dry = self._q15_to_float(int(x_i16))
        if fx_input_dc:
            y, self.in_hp_x, self.in_hp_y = self._dc_block(dry, self.in_hp_x, self.in_hp_y)
            x = y * self.INPUT_DRIVE
        else:
            x = dry * self.INPUT_DRIVE

        if fx_predelay:
            pre = self._q15_to_float(int(self.predelay[self.predelay_idx]))
            self.predelay[self.predelay_idx] = np.int16(i16_sat(self._sat16_from_float(x)))
            self.predelay_idx += 1
            if self.predelay_idx >= self.predelay_len:
                self.predelay_idx = 0
        else:
            pre = x

        if fx_early:
            self.early[self.early_idx] = np.int16(i16_sat(self._sat16_from_float(pre)))
            early = 0.0
            for i in range(self.NUM_EARLY_TAPS):
                ridx = self.early_idx - self.EARLY_TAPS[i]
                if ridx < 0:
                    ridx += self.EARLY_MAX
                early += self.EARLY_GAINS[i] * self._q15_to_float(int(self.early[ridx]))
            self.early_idx += 1
            if self.early_idx >= self.EARLY_MAX:
                self.early_idx = 0
        else:
            early = 0.0

        excite = pre + (0.35 * early)
        if fx_diffuser:
            for i in range(self.NUM_DIFF):
                excite = self._allpass(i, excite, self.DIFF_GAINS[i])

        yv = [0.0] * self.PROC_TANKS
        s = 0.0
        for i in range(self.PROC_TANKS):
            yv[i] = self._tank_read(i, fx_modulation)
            s += yv[i]

        if fx_noise_gate:
            tank_drain = self.SILENCE_TANK_DRAIN if (self.noise_gate < 0.35) else 1.0
        else:
            tank_drain = 1.0

        tank_in_gain = 0.80 - (0.22 * wash)
        if self.killdry:
            tank_in_gain -= 0.08 * wash
        if tank_in_gain < 0.45:
            tank_in_gain = 0.45

        hh = 2.0 / float(self.PROC_TANKS)
        for i in range(self.PROC_TANKS):
            fb = 0.0
            if fx_feedback:
                mixed = (hh * s) - yv[i]
                lp = self.tank_lp[i] + (self.damp_lo_cur * (mixed - self.tank_lp[i]))
                self.tank_lp[i] = lp
                hi = mixed - lp
                shaped = (lp * (1.0 - lf_damp)) + ((1.0 - self.damp_hi_cur) * hi)
                dc = shaped - self.tank_hp_x[i] + (self.DCBLOCK_A * self.tank_hp_y[i])
                self.tank_hp_x[i] = shaped
                self.tank_hp_y[i] = dc
                fb_gain = self.fb_cur * self.tail_cur * (1.0 - (0.10 * lf_damp))
                fb_cap = 0.996 - (0.020 * lf_damp)
                fb_cap += (0.003 if self.killdry else 0.008) * wash
                fb_cap_min = 0.955 if self.killdry else 0.965
                fb_cap_max = 0.992 if self.killdry else 0.994
                if fb_cap < fb_cap_min:
                    fb_cap = fb_cap_min
                if fb_cap > fb_cap_max:
                    fb_cap = fb_cap_max
                if fb_gain > fb_cap:
                    fb_gain = fb_cap
                fb = dc * fb_gain

            in_tank = (excite if ((i & 1) == 0) else -excite) + (0.22 * early) + fb
            in_tank *= tank_in_gain * tank_drain
            in_tank = self._zap_denorm(in_tank)
            self._tank_write(i, in_tank)

        late = 0.0
        for i in range(self.PROC_TANKS):
            late += self.LATE_MIX[i] * yv[i]

        wet_sig = late + (0.30 * early)
        if fx_tone:
            self.tone_lp += self.tone_cur * (wet_sig - self.tone_lp)
            self.tone_lp = self._zap_denorm(self.tone_lp)
            wet_tone = self.tone_lp
        else:
            wet_tone = wet_sig

        if fx_output_dc:
            wet_post, self.out_hp_x, self.out_hp_y = self._dc_block(
                wet_tone, self.out_hp_x, self.out_hp_y
            )
        else:
            wet_post = wet_tone

        in_abs = self._absf(dry)
        wet_abs = self._absf(wet_post)
        if fx_noise_gate:
            if (in_abs < self.SILENCE_IN_THR) and (wet_abs < self.SILENCE_WET_THR):
                if self.silence_count < 0xFFFFFFFF:
                    self.silence_count += 1
            else:
                self.silence_count = 0
            gate_tgt = 0.0 if (self.silence_count > self.SILENCE_HOLD) else 1.0
            self.noise_gate = self._slew(self.noise_gate, gate_tgt, self.SLEW_GATE)
            self.noise_gate = min(max(self.noise_gate, 0.0), 1.0)
        else:
            self.silence_count = 0
            self.noise_gate = 1.0

        if fx_adaptive_norm:
            self.dry_env += self.ENV_SLEW * (in_abs - self.dry_env)
            self.wet_env += self.ENV_SLEW * (wet_abs - self.wet_env)

        wet_drive = max(self.wet_cur, 0.0)
        wet_x = min(wet_drive, 1.0)
        wet_extra = wet_drive - wet_x
        wet_extra_mix = wet_extra
        if wet_extra_mix > 1.0:
            wet_extra_mix = 1.0 + ((wet_extra_mix - 1.0) * 0.35)

        dry_gain = 1.0 - (0.62 * wet_x)
        if dry_gain < 0.02:
            dry_gain = 0.02

        wet_gain = wet_x * (1.12 + (0.92 * wet_x))
        if wet_extra_mix > 0.0:
            wet_gain *= 1.0 + (1.05 * wet_extra_mix)
            dry_gain *= 1.0 - (0.28 * wet_extra_mix)
            if dry_gain < 0.01:
                dry_gain = 0.01

        if wash > 0.0:
            dry_duck = 1.0 - (0.995 * wash)
            if dry_duck < 0.002:
                dry_duck = 0.002
            dry_gain *= dry_duck
            wet_gain *= 1.0 + ((1.25 if self.killdry else 2.15) * wash)

        if self.killdry_cur > 0.0:
            kd = min(max(self.killdry_cur, 0.0), 1.0)
            dry_gain *= 1.0 - kd
            wet_gain *= 1.0 + (0.30 * kd)

        wet_presence = 1.0 + (0.10 * wet_x) + (0.14 * wash)
        if self.killdry_cur > 0.0:
            kd = min(max(self.killdry_cur, 0.0), 1.0)
            wet_presence += 0.08 * kd
        wet_gain *= wet_presence

        if fx_adaptive_norm:
            norm_dyn = (self.dry_env + 0.03) / (self.wet_env + 0.03)
            if norm_dyn < 0.70:
                norm_dyn = 0.70
            norm_max = 2.20 - (0.45 * wet_ext) - (0.25 * decay_ext) - (0.20 * tail_ext)
            norm_max += ((0.35 if self.killdry else 0.95) * wash)
            if norm_max < 1.50:
                norm_max = 1.50
            if self.killdry and norm_max > 1.85:
                norm_max = 1.85
            if norm_dyn > norm_max:
                norm_dyn = norm_max

            norm_mix = 1.0 - (0.70 * wash)
            if self.killdry:
                norm_mix -= 0.20
            if norm_mix < 0.10:
                norm_mix = 0.10
            elif norm_mix > 1.0:
                norm_mix = 1.0

            self.norm_tgt = 1.0 + ((norm_dyn - 1.0) * norm_mix)
            if self.norm_tgt < 0.72:
                self.norm_tgt = 0.72
            elif self.norm_tgt > norm_max:
                self.norm_tgt = norm_max
            self.norm_cur = self._slew(self.norm_cur, self.norm_tgt, self.SLEW_NORM)
        else:
            self.norm_tgt = 1.0
            self.norm_cur = 1.0
        wet_gain *= self.norm_cur

        out = (dry_gain * dry) + (wet_gain * wet_post)
        out *= self.gain_cur * self.noise_gate

        if fx_limiter:
            a = self._absf(out)
            wet_lim = wet_x + (0.7 * wet_extra)
            wet_lim = min(max(wet_lim, 0.0), 1.8)
            threshold = 0.90 - (0.08 * (1.0 if wet_lim > 1.0 else wet_lim))
            threshold -= 0.06 * wash
            if threshold < 0.72:
                threshold = 0.72
            drive = 2.5 + (3.2 * wet_lim)
            drive *= 1.0 + (0.65 * wash)
            if drive > 7.0:
                drive = 7.0
            if self.killdry_cur > 0.0:
                kd = min(max(self.killdry_cur, 0.0), 1.0)
                threshold -= 0.05 * kd
                if threshold < 0.68:
                    threshold = 0.68
                drive *= 1.0 + (0.60 * kd)
                if drive > 8.5:
                    drive = 8.5
            if self.safety:
                threshold -= 0.06 * (0.4 + (0.6 * wash))
                if threshold < 0.62:
                    threshold = 0.62
                drive *= 1.0 + (0.90 * (0.5 + (0.5 * wash)))
                if drive > 12.0:
                    drive = 12.0
            if a > threshold:
                sign = 1.0 if out >= 0.0 else -1.0
                over = a - threshold
                comp = over / (1.0 + (drive * over))
                out = sign * (threshold + comp)

            main_ceiling = 0.985 - (0.04 * wash)
            if main_ceiling < 0.90:
                main_ceiling = 0.90
            out = self._soft_ceiling(out, main_ceiling, 0.14 + (0.08 * wash))

            if self.killdry_cur > 0.0:
                kd = min(max(self.killdry_cur, 0.0), 1.0)
                ceiling = 0.92 - (0.10 * wash) - (0.04 * kd)
                if ceiling < 0.78:
                    ceiling = 0.78
                out = self._soft_ceiling(out, ceiling, 0.10 + (0.12 * wash) + (0.08 * kd))

            if self.safety:
                safety_ceiling = 0.965 - (0.045 * wash)
                if safety_ceiling < 0.88:
                    safety_ceiling = 0.88
                out = self._soft_ceiling(out, safety_ceiling, 0.12 + (0.10 * wash))

        if out > 1.0:
            out = 1.0
        elif out < -1.0:
            out = -1.0

        if (
            fx_noise_gate
            and (self.noise_gate < 0.001)
            and (wet_abs < self.SILENCE_WET_THR)
            and (in_abs < self.SILENCE_IN_THR)
        ):
            return 0
        return int(i16_sat(self._sat16_from_float(out)))


def run_processor(sim, x: np.ndarray) -> tuple[np.ndarray, float]:
    t0 = time.time()
    y = np.empty_like(x, dtype=np.int16)
    proc = sim.process_sample
    for i, s in enumerate(x):
        y[i] = proc(int(s))
    return y, time.time() - t0


def format_metrics(name: str, m: Metrics) -> str:
    return (
        f"{name}: peak={m.peak} rms={m.rms:.6f} clip={m.clip_count} sat={m.sat_count} "
        f"dc={m.dc:.6e} zcr={m.zcr:.6f} hf_ratio={m.hf_ratio:.6f}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline A/B compare: current reverb vs stable reverb")
    ap.add_argument("input_wav", type=Path, help="Input 16-bit PCM WAV")
    ap.add_argument("--seconds", type=float, default=75.0, help="Analyze first N seconds (default: 75)")
    ap.add_argument("--wet", type=int, default=86)
    ap.add_argument("--decay", type=int, default=93)
    ap.add_argument("--tail", type=int, default=100)
    ap.add_argument("--gain", type=int, default=100)
    ap.add_argument("--killdry", type=int, default=0, help="0/1")
    ap.add_argument("--safety", type=int, default=1, help="0/1 防爆音保护")
    ap.add_argument(
        "--current-impl",
        type=str,
        default="native",
        choices=["native", "python"],
        help="Current backend (native=firmware C via DLL, python=sim class)",
    )
    ap.add_argument("--out-dir", type=Path, default=Path("logs/reverb_offline"))
    args = ap.parse_args()

    x, sr = read_wav_mono_i16(args.input_wav)
    n_limit = int(max(1, args.seconds * sr))
    if n_limit < len(x):
        x = x[:n_limit]

    ts = time.strftime("%Y%m%d_%H%M%S")
    out_dir = args.out_dir / ts
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Input: {args.input_wav}")
    print(f"Sample rate: {sr} Hz, samples: {len(x)}, seconds: {len(x)/sr:.2f}")
    print(
        f"Params: wet={args.wet} decay={args.decay} tail={args.tail} gain={args.gain} "
        f"killdry={1 if args.killdry else 0} safety={1 if args.safety else 0}"
    )

    stable = StableReverbSim(
        sr,
        args.wet,
        args.decay,
        min(args.gain, 200),
        args.tail,
        1 if args.killdry else 0,
        1 if args.safety else 0,
    )
    current_backend = "python"
    if args.current_impl == "native" and create_firmware_current_processor is not None:
        try:
            current = create_firmware_current_processor(
                sample_rate_hz=sr,
                wet=args.wet,
                decay=args.decay,
                gain=args.gain,
                tail=args.tail,
                killdry=1 if args.killdry else 0,
                safety=1 if args.safety else 0,
            )
            current.set_switches(None)
            current_backend = "native"
        except Exception:
            current = CurrentReverbSim(
                sr,
                args.wet,
                args.decay,
                args.gain,
                args.tail,
                1 if args.killdry else 0,
                1 if args.safety else 0,
            )
            current_backend = "python(fallback)"
    else:
        current = CurrentReverbSim(
            sr,
            args.wet,
            args.decay,
            args.gain,
            args.tail,
            1 if args.killdry else 0,
            1 if args.safety else 0,
        )

    y_stable, t_stable = run_processor(stable, x)
    y_current, t_current = run_processor(current, x)
    y_diff = np.clip(y_current.astype(np.int32) - y_stable.astype(np.int32), -32768, 32767).astype(
        np.int16
    )

    m_in = compute_metrics(x, 0, sr)
    m_stable = compute_metrics(y_stable, stable.sat_count, sr)
    m_current = compute_metrics(y_current, current.sat_count, sr)
    m_diff = compute_metrics(y_diff, 0, sr)

    # Dry-path linearity smoke test: wet=0 should not strongly distort.
    dry_n = min(len(x), int(sr * 12))
    xs = x[:dry_n]
    # Use unity gain for dry-path linearity check; otherwise gain setting itself
    # dominates the error metric and hides real nonlinear distortion.
    stable_dry = StableReverbSim(sr, 0, args.decay, 100, args.tail, 0, 1 if args.safety else 0)
    if current_backend == "native" and create_firmware_current_processor is not None:
        current_dry = create_firmware_current_processor(
            sample_rate_hz=sr,
            wet=0,
            decay=args.decay,
            gain=100,
            tail=args.tail,
            killdry=0,
            safety=1 if args.safety else 0,
        )
        current_dry.set_switches(None)
    else:
        current_dry = CurrentReverbSim(sr, 0, args.decay, 100, args.tail, 0, 1 if args.safety else 0)
    ys0, _ = run_processor(stable_dry, xs)
    yc0, _ = run_processor(current_dry, xs)
    err_s = (ys0.astype(np.int32) - xs.astype(np.int32)).astype(np.int32)
    err_c = (yc0.astype(np.int32) - xs.astype(np.int32)).astype(np.int32)
    dry_stable_rms_err = float(np.sqrt(np.mean((err_s.astype(np.float64) / 32768.0) ** 2)))
    dry_current_rms_err = float(np.sqrt(np.mean((err_c.astype(np.float64) / 32768.0) ** 2)))

    stable_path = out_dir / "stable_head.wav"
    current_path = out_dir / "current_worktree.wav"
    diff_path = out_dir / "diff_current_minus_stable.wav"
    write_wav_mono_i16(stable_path, y_stable, sr)
    write_wav_mono_i16(current_path, y_current, sr)
    write_wav_mono_i16(diff_path, y_diff, sr)

    report = []
    report.append(f"Input: {args.input_wav}")
    report.append(f"SampleRate: {sr}")
    report.append(f"AnalyzedSeconds: {len(x)/sr:.3f}")
    report.append(
        "Params wet/decay/tail/gain/killdry/safety: "
        f"{args.wet}/{args.decay}/{args.tail}/{args.gain}/{1 if args.killdry else 0}/{1 if args.safety else 0}"
    )
    report.append(f"CurrentBackend: {current_backend}")
    report.append("")
    report.append(format_metrics("Input", m_in))
    report.append(format_metrics("Stable", m_stable))
    report.append(format_metrics("Current", m_current))
    report.append(format_metrics("Diff", m_diff))
    report.append("")
    report.append(f"ProcessTime Stable(s): {t_stable:.3f}")
    report.append(f"ProcessTime Current(s): {t_current:.3f}")
    report.append(f"RealtimeFactor Stable: {t_stable / max(1e-9, len(x)/sr):.3f}")
    report.append(f"RealtimeFactor Current: {t_current / max(1e-9, len(x)/sr):.3f}")
    report.append("")
    report.append(f"DryLinearityRmsErr Stable(wet=0): {dry_stable_rms_err:.8f}")
    report.append(f"DryLinearityRmsErr Current(wet=0): {dry_current_rms_err:.8f}")
    report.append("")
    report.append(f"OutStable: {stable_path}")
    report.append(f"OutCurrent: {current_path}")
    report.append(f"OutDiff: {diff_path}")

    report_path = out_dir / "report.txt"
    report_path.write_text("\n".join(report), encoding="utf-8")

    print("\n".join(report))


if __name__ == "__main__":
    main()
