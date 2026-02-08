from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np

MAX_WET_DECAY = 1200
MAX_TAIL = 1200
MIN_GAIN = 40
MAX_GAIN = 400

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

_ROOT = Path(__file__).resolve().parent.parent
_NATIVE_DIR = _ROOT / "tools" / ".native"
_DLL_PATH = _NATIVE_DIR / "reverb_native.dll"
_BRIDGE_C = _ROOT / "tools" / "reverb_native" / "reverb_native_bridge.c"
_REVERB_C = _ROOT / "src" / "usb_audio" / "reverb_fx.c"
_REVERB_H = _ROOT / "include" / "reverb_fx.h"

_BUILD_LOCK = threading.Lock()
_LIB = None
_LIB_LOCK = threading.Lock()


def clamp(v: int, lo: int, hi: int) -> int:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def normalize_fx_switches(src: dict | None) -> dict[str, bool]:
    out = {k: bool(FX_SWITCH_DEFAULTS.get(k, 1)) for k in FX_SWITCH_KEYS}
    if not src:
        return out
    for k in FX_SWITCH_KEYS:
        if k in src:
            out[k] = bool(src[k])
    return out


def fx_mask_from_switches(sw: dict[str, bool]) -> int:
    mask = 0
    for idx, key in enumerate(FX_SWITCH_KEYS):
        if bool(sw.get(key, False)):
            mask |= (1 << idx)
    return mask & ((1 << len(FX_SWITCH_KEYS)) - 1)


def _needs_rebuild(out_path: Path, sources: list[Path]) -> bool:
    if not out_path.exists():
        return True
    out_mtime = out_path.stat().st_mtime
    for src in sources:
        if src.stat().st_mtime > out_mtime:
            return True
    return False


def _build_native(force: bool = False) -> Path:
    with _BUILD_LOCK:
        _NATIVE_DIR.mkdir(parents=True, exist_ok=True)
        if (not force) and (not _needs_rebuild(_DLL_PATH, [_BRIDGE_C, _REVERB_C, _REVERB_H])):
            return _DLL_PATH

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
            str(_ROOT / "include"),
            "-o",
            str(_DLL_PATH),
            str(_BRIDGE_C),
            str(_REVERB_C),
        ]
        subprocess.run(cmd, check=True, cwd=str(_ROOT))
        return _DLL_PATH


def _load_lib(force_rebuild: bool = False):
    global _LIB
    with _LIB_LOCK:
        if (_LIB is None) or force_rebuild:
            dll_path = _build_native(force=force_rebuild)
            _LIB = ctypes.CDLL(str(dll_path))
            _LIB.rvb_init.argtypes = [
                ctypes.c_uint32,
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
            ]
            _LIB.rvb_init.restype = None
            _LIB.rvb_reset.argtypes = []
            _LIB.rvb_reset.restype = None
            _LIB.rvb_set_params.argtypes = [
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
                ctypes.c_uint16,
            ]
            _LIB.rvb_set_params.restype = None
            _LIB.rvb_get_params.argtypes = [
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_uint16),
            ]
            _LIB.rvb_get_params.restype = None
            _LIB.rvb_set_fx_mask.argtypes = [ctypes.c_uint32]
            _LIB.rvb_set_fx_mask.restype = None
            _LIB.rvb_get_fx_mask.argtypes = []
            _LIB.rvb_get_fx_mask.restype = ctypes.c_uint32
            _LIB.rvb_set_safety.argtypes = [ctypes.c_uint16]
            _LIB.rvb_set_safety.restype = None
            _LIB.rvb_get_safety.argtypes = []
            _LIB.rvb_get_safety.restype = ctypes.c_uint16
            _LIB.rvb_process_sample.argtypes = [ctypes.c_int16]
            _LIB.rvb_process_sample.restype = ctypes.c_int16
            _LIB.rvb_process_block.argtypes = [
                ctypes.POINTER(ctypes.c_int16),
                ctypes.POINTER(ctypes.c_int16),
                ctypes.c_uint32,
            ]
            _LIB.rvb_process_block.restype = ctypes.c_int32
            _LIB.rvb_get_sat_count.argtypes = []
            _LIB.rvb_get_sat_count.restype = ctypes.c_uint32
        return _LIB


class FirmwareCurrentReverbNative:
    """
    Host-side wrapper that executes the exact firmware C implementation
    (`src/usb_audio/reverb_fx.c`) via a native DLL.

    Note: the DSP state in reverb_fx.c is global/static. This wrapper should
    be treated as a singleton processing engine.
    """

    def __init__(
        self,
        sample_rate_hz: int,
        wet: int,
        decay: int,
        gain: int,
        tail: int = 100,
        killdry: int = 0,
        safety: int = 1,
        switches: dict | None = None,
    ):
        self._lib = _load_lib()
        self.sample_rate_hz = int(sample_rate_hz) if int(sample_rate_hz) > 0 else 48000
        self.fx_switches = normalize_fx_switches(switches)

        wet = clamp(int(wet), 0, MAX_WET_DECAY)
        decay = clamp(int(decay), 0, MAX_WET_DECAY)
        gain = clamp(int(gain), MIN_GAIN, MAX_GAIN)
        tail = clamp(int(tail), 0, MAX_TAIL)
        killdry = 1 if int(killdry) else 0
        safety = 1 if int(safety) else 0

        self._lib.rvb_init(
            ctypes.c_uint32(self.sample_rate_hz),
            ctypes.c_uint16(wet),
            ctypes.c_uint16(decay),
            ctypes.c_uint16(gain),
            ctypes.c_uint16(tail),
            ctypes.c_uint16(killdry),
        )
        self._lib.rvb_set_safety(ctypes.c_uint16(safety))
        self._lib.rvb_set_fx_mask(ctypes.c_uint32(fx_mask_from_switches(self.fx_switches)))

    def reset(self) -> None:
        self._lib.rvb_reset()

    def set_switches(self, switches: dict | None) -> None:
        self.fx_switches = normalize_fx_switches(switches)
        mask = fx_mask_from_switches(self.fx_switches)
        self._lib.rvb_set_fx_mask(ctypes.c_uint32(mask))

    def set_params(self, wet: int, decay: int, gain: int, tail: int = 100, killdry: int = 0, safety: int = 1):
        wet = clamp(int(wet), 0, MAX_WET_DECAY)
        decay = clamp(int(decay), 0, MAX_WET_DECAY)
        gain = clamp(int(gain), MIN_GAIN, MAX_GAIN)
        tail = clamp(int(tail), 0, MAX_TAIL)
        killdry = 1 if int(killdry) else 0
        safety = 1 if int(safety) else 0
        self._lib.rvb_set_params(
            ctypes.c_uint16(wet),
            ctypes.c_uint16(decay),
            ctypes.c_uint16(gain),
            ctypes.c_uint16(tail),
            ctypes.c_uint16(killdry),
        )
        self._lib.rvb_set_safety(ctypes.c_uint16(safety))

    def process_sample(self, x_i16: int) -> int:
        return int(self._lib.rvb_process_sample(ctypes.c_int16(int(x_i16))))

    def process_block_i16(self, x: np.ndarray) -> np.ndarray:
        xin = np.ascontiguousarray(x, dtype=np.int16)
        y = np.empty_like(xin)
        n = int(xin.size)
        if n == 0:
            return y
        rc = self._lib.rvb_process_block(
            xin.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
            y.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
            ctypes.c_uint32(n),
        )
        if int(rc) != 0:
            raise RuntimeError(f"rvb_process_block failed: {rc}")
        return y

    @property
    def sat_count(self) -> int:
        return int(self._lib.rvb_get_sat_count())

    @property
    def wet_pct(self) -> int:
        w = ctypes.c_uint16()
        d = ctypes.c_uint16()
        g = ctypes.c_uint16()
        t = ctypes.c_uint16()
        k = ctypes.c_uint16()
        self._lib.rvb_get_params(ctypes.byref(w), ctypes.byref(d), ctypes.byref(g), ctypes.byref(t), ctypes.byref(k))
        return int(w.value)

    @property
    def decay_pct(self) -> int:
        w = ctypes.c_uint16()
        d = ctypes.c_uint16()
        g = ctypes.c_uint16()
        t = ctypes.c_uint16()
        k = ctypes.c_uint16()
        self._lib.rvb_get_params(ctypes.byref(w), ctypes.byref(d), ctypes.byref(g), ctypes.byref(t), ctypes.byref(k))
        return int(d.value)

    @property
    def gain_pct(self) -> int:
        w = ctypes.c_uint16()
        d = ctypes.c_uint16()
        g = ctypes.c_uint16()
        t = ctypes.c_uint16()
        k = ctypes.c_uint16()
        self._lib.rvb_get_params(ctypes.byref(w), ctypes.byref(d), ctypes.byref(g), ctypes.byref(t), ctypes.byref(k))
        return int(g.value)

    @property
    def tail_pct(self) -> int:
        w = ctypes.c_uint16()
        d = ctypes.c_uint16()
        g = ctypes.c_uint16()
        t = ctypes.c_uint16()
        k = ctypes.c_uint16()
        self._lib.rvb_get_params(ctypes.byref(w), ctypes.byref(d), ctypes.byref(g), ctypes.byref(t), ctypes.byref(k))
        return int(t.value)

    @property
    def killdry(self) -> int:
        w = ctypes.c_uint16()
        d = ctypes.c_uint16()
        g = ctypes.c_uint16()
        t = ctypes.c_uint16()
        k = ctypes.c_uint16()
        self._lib.rvb_get_params(ctypes.byref(w), ctypes.byref(d), ctypes.byref(g), ctypes.byref(t), ctypes.byref(k))
        return int(k.value)

    @property
    def safety(self) -> int:
        return int(self._lib.rvb_get_safety())


def create_firmware_current_processor(
    sample_rate_hz: int,
    wet: int,
    decay: int,
    gain: int,
    tail: int,
    killdry: int,
    safety: int,
    switches: dict | None = None,
) -> FirmwareCurrentReverbNative:
    return FirmwareCurrentReverbNative(
        sample_rate_hz=sample_rate_hz,
        wet=wet,
        decay=decay,
        gain=gain,
        tail=tail,
        killdry=killdry,
        safety=safety,
        switches=switches,
    )

