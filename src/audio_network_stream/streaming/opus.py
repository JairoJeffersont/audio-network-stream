"""Codificador Opus configurável para o aiortc.

O codificador Opus padrão do aiortc usa taxa fixa de 96 kbps e reamostra para
quadros de 20 ms. Aqui substituímos apenas o codificador de áudio/Opus por um
que respeita o perfil de qualidade do Audio Network Stream (bitrate, canais,
duração do pacote, FEC, modo de aplicação e VBR), mantendo todo o restante da
pilha WebRTC do aiortc (RTP, RTCP, NACK/RTX, DTLS, ICE).

A substituição é localizada: ``aiortc.rtcrtpsender.get_encoder`` passa a devolver
nosso codificador somente quando o ContextVar ``_opus_context`` está definido —
o que fazemos dentro de ``HubAudioTrack.recv()``. Em qualquer outro caso o
codificador original do aiortc é usado.
"""

from __future__ import annotations

import fractions
import logging
import math
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import av

from audio_network_stream.config.settings import QualityProfile

log = logging.getLogger("ans.streaming.opus")

SAMPLE_RATE = 48000


@dataclass(frozen=True)
class OpusSettings:
    """Parâmetros efetivos entregues ao codificador Opus."""

    bitrate_bps: int
    channels: int
    ptime_ms: int
    fec: bool = True
    application: str = "audio"  # "audio" | "voip" | "lowdelay"
    vbr: bool = True
    content_hint: str = "music"
    packet_loss_percent: int = 5

    @classmethod
    def from_profile(cls, profile: QualityProfile) -> OpusSettings:
        return cls(
            bitrate_bps=profile.bitrate_kbps * 1000,
            channels=profile.channels,
            ptime_ms=profile.ptime_ms,
            fec=profile.fec,
            application=profile.application,
            vbr=profile.vbr,
            content_hint=profile.content_hint,
        )

    @property
    def layout(self) -> str:
        return "stereo" if self.channels == 2 else "mono"

    @property
    def frame_samples(self) -> int:
        return SAMPLE_RATE * self.ptime_ms // 1000


_opus_context: ContextVar[OpusSettings | None] = ContextVar("ans_opus_settings", default=None)
_patch_lock = threading.Lock()
_patched = False
_original_get_encoder = None


def _build_codec(settings: OpusSettings, bitrate_bps: int) -> av.CodecContext:
    codec = av.CodecContext.create("libopus", "w")
    codec.bit_rate = int(bitrate_bps)
    codec.format = "s16"
    codec.layout = settings.layout
    codec.sample_rate = SAMPLE_RATE
    codec.time_base = fractions.Fraction(1, SAMPLE_RATE)
    options = {
        "application": settings.application,
        "frame_duration": str(settings.ptime_ms),
        "fec": "1" if settings.fec else "0",
        "vbr": "on" if settings.vbr else "off",
        "packet_loss": str(int(max(0, min(100, settings.packet_loss_percent)))),
    }
    codec.options = options
    return codec


class ConfigurableOpusEncoder:
    """Codificador Opus que respeita ``OpusSettings`` e o REMB do receptor.

    Implementa a interface ``aiortc.codecs.base.Encoder`` (``encode``/``reset``/
    ``pack``). Cada quadros de entrada deve ter exatamente ``frame_samples``
    amostras em s16 (mono ou estéreo), o que é garantido pelo ``AudioHub``.
    """

    def __init__(self, settings: OpusSettings) -> None:
        self.settings = settings
        self.frame_samples = settings.frame_samples
        self._lock = threading.Lock()
        self._codec: av.CodecContext | None = None
        self._current_bitrate = 0
        self._first_pts: int | None = None
        self._packets_encoded = 0
        self._packets_suppressed = 0

    # ------------------------------------------------------------------ encoder
    def _target_bitrate(self, config) -> int:  # noqa: ANN001
        target = int(self.settings.bitrate_bps)
        remote = getattr(config, "target_bitrate", None) if config is not None else None
        if remote:
            # REMB do receptor: nunca ultrapassa o bitrate configurado.
            try:
                remote_int = int(remote)
            except (TypeError, ValueError):
                remote_int = 0
            if remote_int >= 6000:
                target = min(target, remote_int)
        return max(6000, target)

    def encode(self, frame: av.AudioFrame, *, config=None, force_keyframe: bool = False):  # noqa: ANN001
        """Codifica um AudioFrame e devolve ``(payloads, timestamp_rtp)``."""
        if not isinstance(frame, av.AudioFrame):
            raise TypeError("ConfigurableOpusEncoder espera um av.AudioFrame")
        fmt = frame.format.name if frame.format is not None else ""
        layout = frame.layout.name if frame.layout is not None else ""
        if fmt != "s16" or layout != self.settings.layout:
            raise ValueError(
                f"formato inesperado para o Opus ({fmt}/{layout}); esperado s16/{self.settings.layout}"
            )
        if frame.samples != self.frame_samples:
            raise ValueError(
                f"quadro com {frame.samples} amostras; esperado {self.frame_samples} ({self.settings.ptime_ms} ms)"
            )
        with self._lock:
            target = self._target_bitrate(config)
            if self._codec is None or abs(target - self._current_bitrate) > max(1, int(self._current_bitrate * 0.12)):
                self._codec = _build_codec(self.settings, target)
                self._current_bitrate = target
            packets = self._codec.encode(frame)
            if not packets:
                return [], None
            payloads = [bytes(packet) for packet in packets]
            first_pts = int(packets[0].pts)
            if self._first_pts is None:
                self._first_pts = first_pts
            timestamp = first_pts - self._first_pts
            self._packets_encoded += len(payloads)
            return payloads, timestamp

    def pack(self, packet, *, config=None):  # noqa: ANN001
        """Pacotes já codificados (não usado pelo envio ao vivo, mas exigido pela interface)."""
        timestamp = 0
        if packet.pts is not None and packet.time_base is not None:
            timestamp = int(packet.pts * packet.time_base * SAMPLE_RATE)
        if self._first_pts is None:
            self._first_pts = timestamp
        return [bytes(packet)], timestamp - self._first_pts

    def reset(self) -> None:
        with self._lock:
            self._codec = None
            self._current_bitrate = 0
            self._first_pts = None
            self._packets_encoded = 0
            self._packets_suppressed = 0

    # ------------------------------------------------------------------ helpers
    @property
    def packets_encoded(self) -> int:
        return self._packets_encoded


def install_opus_patch() -> bool:
    """Instala o gancho no aiortc (idempotente). Devolve True se o gancho está ativo."""
    global _patched, _original_get_encoder  # noqa: PLW0603
    with _patch_lock:
        if _patched:
            return True
        try:
            import aiortc.rtcrtpsender as rtcrtpsender  # noqa: PLC0415
            from aiortc.codecs import get_encoder as original  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            log.warning("aiortc incompatível; codificador Opus padrão será usado: %s", exc)
            return False
        _original_get_encoder = original

        def patched_get_encoder(codec):
            try:
                if str(getattr(codec, "mimeType", "")).lower() == "audio/opus":
                    settings = _opus_context.get()
                    if settings is not None:
                        return ConfigurableOpusEncoder(settings)
            except Exception:  # noqa: BLE001
                log.exception("Falha ao criar o codificador Opus configurável; usando o padrão")
            return original(codec)

        rtcrtpsender.get_encoder = patched_get_encoder
        _patched = True
        log.debug("Gancho do codificador Opus instalado no aiortc")
        return True


def is_opus_patch_installed() -> bool:
    return _patched


@contextmanager
def use_opus_settings(settings: OpusSettings | None):
    """Define o ContextVar lido por ``patched_get_encoder``."""
    token = _opus_context.set(settings)
    try:
        yield
    finally:
        _opus_context.reset(token)


def current_opus_settings() -> OpusSettings | None:
    return _opus_context.get()


_OPUS_RTPMAP_RE = re.compile(r"^a=rtpmap:(\d+)\s+opus/48000/2(?:\s|$)", re.IGNORECASE)
_FMTP_LINE_RE = re.compile(r"^a=fmtp:(\d+)(?:\s+(.*))?$", re.IGNORECASE)
_OPUS_STEREO_PARAM_RE = re.compile(r"^(?:stereo|sprop-stereo)\s*=", re.IGNORECASE)


def _format_opus_fmtp(params: str, *, stereo: bool) -> str:
    tokens = [token.strip() for token in params.split(";") if token.strip()]
    tokens = [token for token in tokens if not _OPUS_STEREO_PARAM_RE.match(token)]
    if stereo:
        tokens.extend(("stereo=1", "sprop-stereo=1"))
    return ";".join(tokens)


def ensure_opus_sdp_channels(sdp: str, channels: int) -> str:
    """Ajusta o ``fmtp`` do Opus no SDP para anunciar mono ou estéreo.

    Navegadores como o Chrome só configuram o decodificador Opus em estéreo
    quando o ``fmtp`` do Opus anuncia ``stereo=1``/``sprop-stereo=1``. O aiortc
    gera a resposta sem esse parâmetro; aqui ele é incluído quando o perfil da
    sessão tem 2 canais (e removido quando o perfil é mono).
    """
    if not isinstance(sdp, str) or not sdp:
        return sdp
    stereo = channels == 2
    eol = "\r\n" if "\r\n" in sdp else "\n"
    lines = sdp.split(eol)
    opus_pts = {
        match.group(1)
        for line in lines
        if (match := _OPUS_RTPMAP_RE.match(line)) is not None
    }
    if not opus_pts:
        return sdp

    result: list[str] = []
    seen_fmtp: set[str] = set()
    for line in lines:
        match = _FMTP_LINE_RE.match(line)
        if match is not None and match.group(1) in opus_pts:
            pt = match.group(1)
            seen_fmtp.add(pt)
            params = _format_opus_fmtp(match.group(2) or "", stereo=stereo)
            if params:
                result.append(f"a=fmtp:{pt} {params}")
            continue
        result.append(line)

    if stereo:
        missing = opus_pts - seen_fmtp
        if missing:
            complete: list[str] = []
            for line in result:
                complete.append(line)
                match = _OPUS_RTPMAP_RE.match(line)
                if match is not None and match.group(1) in missing:
                    complete.append(f"a=fmtp:{match.group(1)} stereo=1;sprop-stereo=1")
            result = complete

    return eol.join(result)


def describe_profile(profile: QualityProfile) -> dict:
    """Resumo legível do perfil para a interface e para os clientes."""
    return {
        "profile": profile.key,
        "label": profile.label,
        "description": profile.description,
        "codec": "opus",
        "bitrate_kbps": profile.bitrate_kbps,
        "channels": profile.channels,
        "sample_rate": profile.sample_rate,
        "ptime_ms": profile.ptime_ms,
        "fec": profile.fec,
        "application": profile.application,
        "playback_buffer_ms": profile.playback_buffer_ms,
        "frames_per_second": int(math.ceil(1000 / profile.ptime_ms)),
        "estimated_kbps_per_client": round(
            profile.bitrate_kbps * 1.08 + 4
        ),  # Opus + cabeçalhos RTP/UDP/IP aproximados
    }
