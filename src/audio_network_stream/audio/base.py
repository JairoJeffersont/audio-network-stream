"""Tipos base da camada de áudio: dispositivos, provedores e streams de captura."""

from __future__ import annotations

import abc
from collections.abc import Callable
from dataclasses import asdict, dataclass


class CaptureError(RuntimeError):
    """Falha ao abrir ou ler de um dispositivo de captura."""


@dataclass(frozen=True)
class DeviceInfo:
    """Um dispositivo/fonte de áudio selecionável na interface."""

    id: str
    name: str
    kind: str  # "input" (microfone/entrada) ou "loopback" (áudio do sistema)
    backend: str  # "pulse" | "portaudio" | "wasapi-loopback"
    is_default: bool = False
    channels: int = 2
    sample_rate: int = 48000
    description: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def kind_label(self) -> str:
        return "Áudio do sistema" if self.kind == "loopback" else "Entrada de áudio"


AudioCallback = Callable[[bytes], None]
ErrorCallback = Callable[[Exception], None]


def device_signature(devices: list[DeviceInfo]) -> tuple:
    """Assinatura estável para detectar mudanças na lista de dispositivos."""
    return tuple((d.id, d.name, d.kind, d.is_default, d.backend) for d in devices)


class CaptureStream(abc.ABC):
    """Stream de captura que entrega PCM s16le entrelaçado via callback."""

    def __init__(
        self,
        device: DeviceInfo,
        sample_rate: int = 48000,
        channels: int = 2,
        chunk_ms: int = 10,
    ) -> None:
        self.device = device
        self.requested_sample_rate = int(sample_rate)
        self.requested_channels = int(channels)
        self.chunk_ms = int(chunk_ms)
        self.actual_sample_rate = int(sample_rate)
        self.actual_channels = int(channels)

    @abc.abstractmethod
    def start(self, on_audio: AudioCallback, on_error: ErrorCallback) -> None:
        """Inicia a captura. ``on_audio`` recebe bytes PCM s16le; ``on_error`` é
        chamado no máximo uma vez quando a captura falha ou termina inesperadamente."""

    @abc.abstractmethod
    def stop(self) -> None:
        """Interrompe a captura e libera todos os recursos (idempotente)."""

    def __enter__(self) -> CaptureStream:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()


class DeviceProvider(abc.ABC):
    """Fonte de dispositivos de áudio de uma plataforma/backend."""

    name: str = "base"

    @abc.abstractmethod
    def list_devices(self) -> list[DeviceInfo]:
        """Enumera os dispositivos disponíveis (pode lançar em caso de falha do backend)."""

    @abc.abstractmethod
    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        """Cria (sem iniciar) um stream de captura para o dispositivo."""
