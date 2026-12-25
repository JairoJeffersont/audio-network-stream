"""Medição de nível (VU Meter) a partir de amostras PCM int16."""

from __future__ import annotations

import math
import threading
import time

import numpy as np

MIN_DB = -90.0
FULL_SCALE = 32768.0


def _to_db(value: float) -> float:
    if value <= 0.0:
        return MIN_DB
    return max(MIN_DB, min(0.0, 20.0 * math.log10(value)))


def compute_levels(samples: np.ndarray) -> dict:
    """Calcula RMS/pico em dBFS por canal.

    ``samples`` tem formato ``(n_amostras, canais)`` em int16. Para fontes mono,
    os valores são replicados nos dois canais para a interface exibir L/R iguais.
    """
    if samples.ndim == 1:
        samples = samples.reshape(-1, 1)
    if samples.size == 0:
        return {
            "rms_db": [MIN_DB, MIN_DB],
            "peak_db": [MIN_DB, MIN_DB],
            "channels": int(samples.shape[1]) if samples.ndim == 2 else 1,
            "clipped": False,
            "silent": True,
        }
    data = samples.astype(np.float32) / FULL_SCALE
    n_channels = data.shape[1]
    peak = np.max(np.abs(data), axis=0)
    rms = np.sqrt(np.mean(np.square(data), axis=0))
    peak_db = [_to_db(float(v)) for v in peak]
    rms_db = [_to_db(float(v)) for v in rms]
    if n_channels == 1:
        peak_db = [peak_db[0], peak_db[0]]
        rms_db = [rms_db[0], rms_db[0]]
    else:
        peak_db, rms_db = peak_db[:2], rms_db[:2]
    clipped = bool(np.any(np.abs(samples.astype(np.int32)) >= 32767))
    silent = bool(np.max(np.abs(data)) < 1e-5)
    return {
        "rms_db": [round(v, 2) for v in rms_db],
        "peak_db": [round(v, 2) for v in peak_db],
        "channels": int(n_channels),
        "clipped": clipped,
        "silent": silent,
    }


class VUMeter:
    """Último nível medido, seguro para leitura concorrente entre threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data = {
            "rms_db": [MIN_DB, MIN_DB],
            "peak_db": [MIN_DB, MIN_DB],
            "channels": 2,
            "clipped": False,
            "silent": True,
            "active": False,
            "updated_at": 0.0,
        }

    def update(self, samples: np.ndarray) -> None:
        levels = compute_levels(samples)
        levels["active"] = True
        levels["updated_at"] = time.time()
        with self._lock:
            self._data = levels

    def reset(self, active: bool = False) -> None:
        with self._lock:
            self._data = {
                "rms_db": [MIN_DB, MIN_DB],
                "peak_db": [MIN_DB, MIN_DB],
                "channels": self._data.get("channels", 2),
                "clipped": False,
                "silent": True,
                "active": active,
                "updated_at": time.time(),
            }

    def snapshot(self) -> dict:
        with self._lock:
            data = dict(self._data)
            data["rms_db"] = list(data["rms_db"])
            data["peak_db"] = list(data["peak_db"])
            return data
