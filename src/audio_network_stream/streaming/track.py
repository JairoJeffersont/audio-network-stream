"""Faixa de áudio (MediaStreamTrack) que entrega os quadros do AudioHub ao aiortc."""

from __future__ import annotations

import asyncio
import fractions
import logging

import av
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack

from audio_network_stream.audio.pipeline import AudioHub, Subscription
from audio_network_stream.streaming.opus import OpusSettings, _opus_context

log = logging.getLogger("ans.streaming.track")

SAMPLE_RATE = 48000


class HubAudioTrack(MediaStreamTrack):
    """Uma instância por cliente: cada conexão tem sua própria assinatura no hub.

    O ``recv`` define o ContextVar com as configurações Opus desta sessão antes de
    aguardar o próximo quadro; quando o aiortc criar o codificador, o gancho em
    ``opus.patched_get_encoder`` lerá esse ContextVar.
    """

    kind = "audio"

    def __init__(self, hub: AudioHub, opus_settings: OpusSettings, session_id: str) -> None:
        super().__init__()
        self.hub = hub
        self.opus_settings = opus_settings
        self.session_id = session_id
        self.contentHint = opus_settings.content_hint
        self.subscription: Subscription = hub.subscribe()
        self._closed = False
        self._received = 0

    @property
    def frames_received(self) -> int:
        return self._received

    @property
    def frames_dropped(self) -> int:
        return self.subscription.dropped

    async def recv(self) -> av.AudioFrame:
        if self._closed:
            raise MediaStreamError
        # Garante que o codificador criado pelo aiortc use este perfil.
        _opus_context.set(self.opus_settings)
        try:
            item = await self.subscription.queue.get()
        except asyncio.CancelledError:
            raise
        if item is None or self._closed:
            raise MediaStreamError
        frame_bytes, pts = item
        settings = self.opus_settings
        frame = av.AudioFrame(format="s16", layout=settings.layout, samples=settings.frame_samples)
        frame.planes[0].update(frame_bytes)
        frame.sample_rate = SAMPLE_RATE
        frame.time_base = fractions.Fraction(1, SAMPLE_RATE)
        frame.pts = pts
        self._received += 1
        return frame

    def stop(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.hub.unsubscribe(self.subscription)
            except Exception:  # noqa: BLE001
                log.debug("Falha ao remover assinatura da faixa", exc_info=True)
            try:
                self.subscription.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            super().stop()
        except Exception:  # noqa: BLE001
            pass
