"""Conversão de canais e reamostragem incremental (streaming) com numpy."""

from __future__ import annotations

import numpy as np


def mix_channels(samples: np.ndarray, out_channels: int) -> np.ndarray:
    """Converte o número de canais de ``(n, canais)`` int16 para ``out_channels`` (1 ou 2)."""
    if samples.ndim == 1:
        samples = samples.reshape(-1, 1)
    in_channels = samples.shape[1]
    if out_channels not in (1, 2):
        raise ValueError("out_channels deve ser 1 ou 2")
    if in_channels == out_channels:
        return samples
    if in_channels == 1 and out_channels == 2:
        return np.repeat(samples, 2, axis=1)
    if in_channels == 2 and out_channels == 1:
        mixed = (samples[:, 0].astype(np.int32) + samples[:, 1].astype(np.int32)) // 2
        return mixed.astype(np.int16).reshape(-1, 1)
    # >2 canais de entrada: usamos os dois primeiros canais (frontais L/R),
    # descartando os demais. É previsível e não mistura canais surround no estéreo.
    if out_channels == 1:
        mixed = (samples[:, 0].astype(np.int32) + samples[:, 1].astype(np.int32)) // 2
        return mixed.astype(np.int16).reshape(-1, 1)
    return samples[:, :2].astype(np.int16)


class AudioConverter:
    """Converte PCM int16 de ``(src_rate, src_channels)`` para ``(dst_rate, dst_channels)``.

    Mantém estado entre blocos para que a reamostragem linear seja contínua (sem
    descontinuidades nas fronteiras dos blocos). Quando as taxas coincidem, apenas
    o mix de canais é aplicado, sem qualquer custo de reamostragem.
    """

    def __init__(
        self, src_rate: int, src_channels: int, dst_rate: int = 48000, dst_channels: int = 2
    ) -> None:
        if src_rate <= 0 or dst_rate <= 0:
            raise ValueError("taxas de amostragem inválidas")
        self.src_rate = int(src_rate)
        self.src_channels = int(src_channels)
        self.dst_rate = int(dst_rate)
        self.dst_channels = int(dst_channels)
        self._pending = np.zeros((0, dst_channels), dtype=np.float32)
        self._offset = 0.0
        self._step = self.src_rate / self.dst_rate

    @property
    def needs_resample(self) -> bool:
        return self.src_rate != self.dst_rate

    def reset(self) -> None:
        self._pending = np.zeros((0, self.dst_channels), dtype=np.float32)
        self._offset = 0.0

    def convert(self, samples: np.ndarray) -> np.ndarray:
        """Recebe ``(n, src_channels)`` int16 e devolve ``(m, dst_channels)`` int16."""
        if samples.ndim == 1:
            samples = samples.reshape(-1, 1)
        if samples.shape[1] != self.src_channels:
            if samples.shape[1] < self.src_channels:
                raise ValueError(
                    f"esperados {self.src_channels} canais, recebidos {samples.shape[1]}"
                )
            samples = samples[:, : self.src_channels]
        mixed = mix_channels(samples, self.dst_channels)
        if not self.needs_resample:
            return mixed

        if len(mixed) == 0:
            return np.zeros((0, self.dst_channels), dtype=np.int16)

        data = mixed.astype(np.float32)
        pending = np.concatenate([self._pending, data], axis=0) if len(self._pending) else data
        n = len(pending)
        step = self._step
        start = self._offset
        if n < 2:
            self._pending = pending
            return np.zeros((0, self.dst_channels), dtype=np.int16)

        # posições de saída: start + k*step, exigindo idx+1 < n para interpolar
        k_max = int((n - 1 - start) // step) if n - 1 - start >= 0 else -1
        if k_max < 0:
            self._pending = pending
            return np.zeros((0, self.dst_channels), dtype=np.int16)
        positions = start + np.arange(k_max + 1, dtype=np.float64) * step
        idx = np.floor(positions).astype(np.int64)
        # Em aritmética de ponto flutuante, a última posição pode cair exatamente
        # sobre a última amostra disponível (idx == n - 1); nesse caso frac é ~0 e
        # repetir a última amostra evita um índice fora dos limites.
        nxt = np.minimum(idx + 1, n - 1)
        frac = (positions - idx).astype(np.float32)[:, None]
        out = pending[idx] * (1.0 - frac) + pending[nxt] * frac
        out_i16 = np.clip(np.rint(out), -32768, 32767).astype(np.int16)

        next_pos = start + (k_max + 1) * step
        drop = int(np.floor(next_pos))
        if drop > 0:
            pending = pending[drop:]
            next_pos -= drop
        self._pending = pending
        self._offset = next_pos
        return out_i16
