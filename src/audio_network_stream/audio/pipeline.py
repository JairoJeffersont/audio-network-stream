"""Pipeline de áudio: converte a captura em quadros e distribui para cada cliente.

O ``AudioHub`` recebe PCM da thread de captura, converte taxa/canais para o
formato do perfil de qualidade, atualiza o VU Meter (sempre, mesmo com a
transmissão parada) e entrega quadros de duração fixa (ptime) a cada assinante
através de uma fila própria. Se um cliente não consumir com rapidez suficiente,
apenas a fila dele descarta os quadros mais antigos (drop-oldest) — os demais
clientes não são afetados.
"""

from __future__ import annotations

import asyncio
import logging
import threading

import numpy as np

from audio_network_stream.audio.resample import AudioConverter
from audio_network_stream.audio.vu import VUMeter
from audio_network_stream.config.settings import QualityProfile

log = logging.getLogger("ans.audio.pipeline")


class Subscription:
    """Fila limitada de quadros de um cliente. Drop-oldest em caso de sobrecarga."""

    __slots__ = ("id", "queue", "dropped", "delivered", "maxsize")

    def __init__(self, sub_id: int, maxsize: int) -> None:
        self.id = sub_id
        self.maxsize = max(2, int(maxsize))
        self.queue: asyncio.Queue[tuple[bytes, int] | None] = asyncio.Queue(maxsize=self.maxsize)
        self.dropped = 0
        self.delivered = 0

    def push(self, item: tuple[bytes, int]) -> None:
        try:
            self.queue.put_nowait(item)
            self.delivered += 1
            return
        except asyncio.QueueFull:
            pass
        try:
            self.queue.get_nowait()
            self.dropped += 1
        except asyncio.QueueEmpty:
            pass
        try:
            self.queue.put_nowait(item)
            self.delivered += 1
        except asyncio.QueueFull:
            self.dropped += 1

    def close(self) -> None:
        """Acorda o consumidor com um sentinel ``None`` (fila cheia é esvaziada antes)."""
        while True:
            try:
                self.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                break
        try:
            self.queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def drain(self) -> None:
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break


class AudioHub:
    """Núcleo de distribuição de áudio entre a captura e as conexões WebRTC."""

    def __init__(
        self,
        profile: QualityProfile,
        loop: asyncio.AbstractEventLoop,
        queue_ms: int = 200,
    ) -> None:
        self.loop = loop
        self.vu = VUMeter()
        self.queue_ms = int(queue_ms)
        self._lock = threading.Lock()
        self._subs: dict[int, Subscription] = {}
        self._next_sub_id = 1
        self._streaming = False
        self._profile = profile
        self._src_rate = profile.sample_rate
        self._src_channels = profile.channels
        self._converter = AudioConverter(
            self._src_rate, self._src_channels, profile.sample_rate, profile.channels
        )
        self._carry = bytearray()
        self._pts = 0
        self._queue_frames = max(2, self.queue_ms // max(1, profile.ptime_ms))
        self.frames_published = 0
        self.frames_delivered = 0

    # ------------------------------------------------------------------ formato
    @property
    def profile(self) -> QualityProfile:
        with self._lock:
            return self._profile

    @property
    def streaming(self) -> bool:
        return self._streaming

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def configure(self, profile: QualityProfile) -> None:
        """Aplica um novo perfil (formato dos quadros). Deve ser chamado com a transmissão parada."""
        with self._lock:
            self._profile = profile
            self._queue_frames = max(2, self.queue_ms // max(1, profile.ptime_ms))
            self._converter = AudioConverter(
                self._src_rate, self._src_channels, profile.sample_rate, profile.channels
            )
            self._carry.clear()
            self._pts = 0

    def set_source_format(self, rate: int, channels: int) -> None:
        """Informa o formato real da captura (após abrir o stream)."""
        rate = int(rate)
        channels = int(channels)
        if rate <= 0 or channels <= 0:
            raise ValueError("formato de origem inválido")
        with self._lock:
            if (rate, channels) == (self._src_rate, self._src_channels):
                return
            self._src_rate = rate
            self._src_channels = channels
            self._converter = AudioConverter(
                rate, channels, self._profile.sample_rate, self._profile.channels
            )
            self._carry.clear()
            self._pts = 0

    def reset_buffers(self) -> None:
        with self._lock:
            self._carry.clear()
            self._pts = 0

    # ---------------------------------------------------------------- streaming
    def set_streaming(self, active: bool) -> None:
        """Liga/desliga o encaminhamento para os clientes (o VU continua funcionando)."""
        with self._lock:
            self._streaming = bool(active)
            self._carry.clear()
            self._pts = 0
        try:
            self.loop.call_soon_threadsafe(self._clear_subscriber_queues)
        except RuntimeError:
            pass  # loop já encerrado

    def _clear_subscriber_queues(self) -> None:
        for sub in list(self._subs.values()):
            sub.drain()

    # --------------------------------------------------------------- assinantes
    def subscribe(self) -> Subscription:
        """Cria uma assinatura. Deve ser chamado na thread do event loop."""
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            maxsize = self._queue_frames
        sub = Subscription(sub_id, maxsize)
        self._subs[sub_id] = sub
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs.pop(sub.id, None)
        sub.drain()

    # -------------------------------------------------------------- entrada PCM
    def on_pcm(self, pcm: bytes, src_rate: int | None = None, src_channels: int | None = None) -> None:
        """Recebe um bloco PCM s16le da thread de captura. Não bloqueia."""
        if not pcm:
            return
        if src_rate is not None and src_channels is not None:
            self.set_source_format(src_rate, src_channels)
        pending: list[tuple[bytes, int]] = []
        with self._lock:
            profile = self._profile
            channels = self._src_channels
            usable = len(pcm) - (len(pcm) % (2 * channels))
            if usable <= 0:
                return
            samples = np.frombuffer(pcm[:usable], dtype="<i2").reshape(-1, channels)
            converted = self._converter.convert(samples)
            if converted.size == 0:
                return
            self.vu.update(converted)
            if not self._streaming or not self._subs:
                # Sem clientes: mantém apenas o VU; descarta o carry para não
                # entregar áudio antigo quando um cliente se conectar.
                self._carry.clear()
                self._pts = 0
                return
            self._carry.extend(converted.astype("<i2", copy=False).tobytes())
            frame_bytes = profile.frame_bytes
            frame_samples = profile.frame_samples
            while len(self._carry) >= frame_bytes:
                frame = bytes(self._carry[:frame_bytes])
                del self._carry[:frame_bytes]
                pts = self._pts
                self._pts += frame_samples
                pending.append((frame, pts))
        if pending:
            try:
                self.loop.call_soon_threadsafe(self._deliver, pending)
            except RuntimeError:
                pass  # loop encerrado durante o shutdown

    def _deliver(self, frames: list[tuple[bytes, int]]) -> None:
        """Executa no event loop: entrega os quadros a cada assinante."""
        subs = list(self._subs.values())
        if not subs:
            return
        for frame, pts in frames:
            self.frames_published += 1
            for sub in subs:
                sub.push((frame, pts))
                self.frames_delivered += 1
