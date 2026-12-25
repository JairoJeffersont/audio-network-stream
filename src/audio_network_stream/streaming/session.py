"""Sessão de um cliente: conexão WebRTC (aiortc), sinalização e métricas reais.

Cada cliente tem sua própria ``RTCPeerConnection``, sua própria faixa
``HubAudioTrack`` (assinatura independente no AudioHub) e seu próprio estado.
Um cliente lento, desconectado ou com erro nunca interfere nos demais.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from aiortc import (
    RTCConfiguration,
    RTCIceCandidate,
    RTCPeerConnection,
    RTCRtpSender,
    RTCSessionDescription,
)
from aiortc.sdp import candidate_from_sdp
from starlette.websockets import WebSocket

from audio_network_stream.streaming.opus import OpusSettings, ensure_opus_sdp_channels
from audio_network_stream.streaming.track import HubAudioTrack

log = logging.getLogger("ans.streaming.session")

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_text(value: Any, max_len: int = 60) -> str:
    """Remove caracteres de controle e limita o tamanho de textos vindos do cliente."""
    if not isinstance(value, str):
        return ""
    cleaned = _CONTROL_CHARS.sub(" ", value)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len].strip()


def parse_user_agent(ua: str) -> tuple[str, str, str]:
    """Extrai (navegador, sistema, tipo_dispositivo) de um User-Agent. Valores aproximados."""
    ua = ua or ""
    browser = "Navegador"
    if "Edg/" in ua or "EdgA/" in ua or "EdgiOS/" in ua:
        browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        browser = "Opera"
    elif "SamsungBrowser/" in ua:
        browser = "Samsung Internet"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Safari/" in ua and "Version/" in ua:
        browser = "Safari"
    os_name = "Outro"
    if "Android" in ua:
        os_name = "Android"
    elif "iPhone" in ua or "iPad" in ua or "iPod" in ua:
        os_name = "iOS"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    if "iPad" in ua or ("Android" in ua and "Mobile" not in ua) or "Tablet" in ua:
        device_type = "tablet"
    elif "Mobi" in ua or "iPhone" in ua or "Android" in ua:
        device_type = "mobile"
    else:
        device_type = "desktop"
    return browser, os_name, device_type


def client_identity(payload: Any) -> dict:
    """Normaliza as informações do cliente enviadas na oferta (nome, tipo, navegador)."""
    payload = payload if isinstance(payload, dict) else {}
    ua_browser, ua_os, ua_type = parse_user_agent(str(payload.get("ua", ""))[:512])
    browser = sanitize_text(payload.get("browser"), 32) or ua_browser
    os_name = sanitize_text(payload.get("os"), 32) or ua_os
    device_type = sanitize_text(payload.get("type"), 16).lower()
    if device_type not in {"mobile", "tablet", "desktop"}:
        device_type = ua_type
    name = sanitize_text(payload.get("name"), 60)
    if not name:
        name = f"{browser} em {os_name}".strip()
    return {"name": name or "Dispositivo", "device_type": device_type, "browser": browser, "os": os_name}


def classify_quality(
    loss_percent: float | None, rtt_ms: float | None, jitter_ms: float | None
) -> str:
    """Classifica a qualidade a partir de métricas reais (None = ainda indisponível)."""
    if loss_percent is None and rtt_ms is None and jitter_ms is None:
        return "unknown"
    loss = float(loss_percent or 0.0)
    rtt = float(rtt_ms or 0.0)
    jitter = float(jitter_ms or 0.0)
    if loss < 0.5 and rtt <= 40 and jitter <= 12:
        return "excellent"
    if loss < 2.0 and rtt <= 90 and jitter <= 30:
        return "good"
    if loss < 5.0 and rtt <= 180 and jitter <= 60:
        return "fair"
    return "poor"


@dataclass
class ClientMetrics:
    rtt_ms: float | None = None
    jitter_ms: float | None = None
    loss_percent: float | None = None
    bitrate_kbps: float | None = None
    packets_sent: int = 0
    bytes_sent: int = 0
    quality: str = "unknown"
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class ClientSession:
    """Uma conexão de reprodução WebRTC de um cliente."""

    DISCONNECT_GRACE_S = 10.0

    def __init__(
        self,
        manager,  # noqa: ANN001 - StreamManager (evita import circular)
        *,
        ip: str,
        ws: WebSocket,
        identity: dict,
        track: HubAudioTrack,
        opus_settings: OpusSettings,
        playback_buffer_ms: int,
        quality_descriptor: dict,
        session_id: str | None = None,
    ) -> None:
        self.manager = manager
        self.id = session_id or uuid.uuid4().hex[:12]
        self.ip = ip
        self._ws = ws
        self.name: str = identity["name"]
        self.device_type: str = identity["device_type"]
        self.browser: str = identity["browser"]
        self.os: str = identity["os"]
        self.track = track
        self.opus_settings = opus_settings
        self.playback_buffer_ms = int(playback_buffer_ms)
        self.quality_descriptor = dict(quality_descriptor)
        self.created_at = time.time()
        self.connected_at: float | None = None
        self.state = "negotiating"  # negotiating | connected | disconnected | failed | closed
        self.playing = False
        self.metrics = ClientMetrics()
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.sender = self.pc.addTrack(track)
        self._prefer_opus()
        self._send_lock = asyncio.Lock()
        self._closed = False
        self._closing = False
        self._grace_timer: asyncio.TimerHandle | None = None
        self._fail_task: asyncio.Task | None = None
        self._prev_bytes: int | None = None
        self._prev_time: float | None = None
        self._ema_kbps: float | None = None
        self._registered = False
        self._setup_handlers()

    # ------------------------------------------------------------------ setup
    def _prefer_opus(self) -> None:
        """Prioriza Opus na negociação, quando o aiortc expõe a API."""
        try:
            transceivers = self.pc.getTransceivers()
            for transceiver in transceivers:
                if getattr(transceiver, "sender", None) is not self.sender:
                    continue
                set_prefs = getattr(transceiver, "setCodecPreferences", None)
                if set_prefs is None:
                    continue
                caps = RTCRtpSender.getCapabilities("audio")
                opus = [c for c in caps.codecs if str(c.mimeType).lower() == "audio/opus"]
                if opus:
                    set_prefs(opus)
                    log.debug("Sessão %s: preferência de codec definida para Opus", self.id)
        except Exception:  # noqa: BLE001
            log.debug("Não foi possível priorizar Opus explicitamente", exc_info=True)

    def _setup_handlers(self) -> None:
        @self.pc.on("connectionstatechange")
        async def _on_connection_state() -> None:
            await self._handle_connection_state()

        # Os candidatos do servidor já seguem completos no SDP de resposta
        # (aiortc coleta ICE antes de concluir setLocalDescription); não é
        # necessário trickle do servidor para o cliente.

    async def _handle_connection_state(self) -> None:
        if self._closed or self._closing:
            return
        state = self.pc.connectionState
        if state == "connected":
            self._cancel_grace()
            if self.state != "connected" or self.connected_at is None:
                self.state = "connected"
                self.connected_at = self.connected_at or time.time()
                log.info(
                    "Cliente conectado: %s (%s, %s) de %s — sessão %s",
                    self.name, self.browser, self.device_type, self.ip, self.id,
                )
                self.manager.notify_clients_changed()
        elif state == "disconnected":
            if self.state != "disconnected":
                self.state = "disconnected"
                log.info("Cliente instável (disconnected): %s — sessão %s", self.name, self.id)
                self.manager.notify_clients_changed()
                self._schedule_grace()
        elif state == "failed":
            if self.state != "failed":
                self.state = "failed"
                log.warning("Conexão falhou: %s — sessão %s", self.name, self.id)
                self.manager.notify_clients_changed()
                self._fail_task = asyncio.create_task(
                    self.close(
                        reason="A conexão com o transmissor falhou. Tentando reconectar…",
                        code="connection_failed",
                        ws_code=4011,
                    )
                )
        elif state == "closed":
            if not self._closed and not self._closing:
                self.state = "closed"
                self.manager.remove_session(self.id)

    def _schedule_grace(self) -> None:
        self._cancel_grace()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self.pc.connectionState == "disconnected":
            grace = float(getattr(self.manager, "disconnect_grace", self.DISCONNECT_GRACE_S))
            self._grace_timer = loop.call_later(max(0.1, grace), self._on_grace_expired)

    def _cancel_grace(self) -> None:
        if self._grace_timer is not None:
            self._grace_timer.cancel()
            self._grace_timer = None

    def _on_grace_expired(self) -> None:
        self._grace_timer = None
        if self._closed or self._closing:
            return
        if self.pc.connectionState in {"disconnected", "failed", "closed"}:
            log.info("Cliente não reconectou a tempo: %s — sessão %s", self.name, self.id)
            self._fail_task = asyncio.create_task(
                self.close(
                    reason="A conexão foi perdida por muito tempo. Tentando reconectar…",
                    code="connection_lost",
                    ws_code=4011,
                )
            )

    # ------------------------------------------------------------ sinalização
    async def negotiate(self, offer_sdp: str) -> str:
        """Aplica a oferta do cliente e devolve o SDP de resposta."""
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        answer = await self.pc.createAnswer()
        await self.pc.setLocalDescription(answer)
        local = self.pc.localDescription
        if local is None or not local.sdp:
            raise RuntimeError("falha ao gerar a resposta SDP")
        return ensure_opus_sdp_channels(local.sdp, self.opus_settings.channels)

    async def add_remote_candidate(self, payload: dict) -> bool:
        raw = payload.get("candidate")
        if not isinstance(raw, str):
            return False
        candidate_str = raw.strip()
        if candidate_str.startswith("candidate:"):
            candidate_str = candidate_str[len("candidate:"):]
        if not candidate_str:
            return False  # fim de candidatos (end-of-candidates)
        try:
            candidate: RTCIceCandidate = candidate_from_sdp(candidate_str)
            sdp_mid = payload.get("sdpMid")
            candidate.sdpMid = str(sdp_mid) if sdp_mid is not None else None
            sdp_index = payload.get("sdpMLineIndex")
            if sdp_index is not None:
                candidate.sdpMLineIndex = int(sdp_index)
            await self.pc.addIceCandidate(candidate)
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("Candidato ICE inválido ignorado (%s): %s", self.name, exc)
            return False

    async def send_json(self, payload: dict) -> bool:
        if self._closed:
            return False
        async with self._send_lock:
            try:
                await asyncio.wait_for(self._ws.send_json(payload), timeout=3.0)
                return True
            except Exception:  # noqa: BLE001
                log.debug("Falha ao enviar mensagem ao cliente %s", self.id, exc_info=True)
                return False

    # ---------------------------------------------------------------- métricas
    async def collect_stats(self) -> dict:
        """Lê estatísticas reais do WebRTC (RTCP RR/REMB/ICE) e atualiza as métricas."""
        if self._closed:
            return self.metrics.to_dict()
        try:
            report = await asyncio.wait_for(self.pc.getStats(), timeout=3.0)
        except Exception as exc:  # noqa: BLE001
            log.debug("getStats falhou para %s: %s", self.id, exc)
            return self.metrics.to_dict()
        outbound = None
        remote_inbound = None
        pair = None
        for stat in report.values():
            kind = getattr(stat, "type", "")
            if kind == "outbound-rtp" and getattr(stat, "kind", "audio") == "audio":
                outbound = stat
            elif kind == "remote-inbound-rtp":
                remote_inbound = stat
            elif kind == "candidate-pair":
                if getattr(stat, "nominated", False) or getattr(stat, "state", "") == "succeeded":
                    if pair is None or getattr(stat, "nominated", False):
                        pair = stat
        now = time.monotonic()
        if outbound is not None:
            sent_bytes = int(getattr(outbound, "bytesSent", 0) or 0)
            self.metrics.packets_sent = int(getattr(outbound, "packetsSent", 0) or 0)
            self.metrics.bytes_sent = sent_bytes
            # A janela de medição precisa de pelo menos 0,4 s. Se collect_stats()
            # for chamado mais vezes que isso (intervalo configurável), mantemos a
            # referência anterior para que a janela continue acumulando — do
            # contrário o bitrate jamais seria calculado.
            if self._prev_bytes is None or self._prev_time is None:
                self._prev_bytes = sent_bytes
                self._prev_time = now
            else:
                delta_t = now - self._prev_time
                if delta_t >= 0.4:
                    delta_bits = max(0, sent_bytes - self._prev_bytes) * 8
                    instant = delta_bits / 1000.0 / delta_t
                    self._ema_kbps = (
                        instant if self._ema_kbps is None else (0.5 * self._ema_kbps + 0.5 * instant)
                    )
                    self.metrics.bitrate_kbps = round(self._ema_kbps, 1)
                    self._prev_bytes = sent_bytes
                    self._prev_time = now
        rtt_s: float | None = None
        if remote_inbound is not None:
            value = getattr(remote_inbound, "roundTripTime", None)
            if value is not None:
                rtt_s = float(value)
            fraction = getattr(remote_inbound, "fractionLost", None)
            if fraction is not None:
                self.metrics.loss_percent = round(max(0.0, min(100.0, float(fraction) * 100.0)), 2)
            jitter = getattr(remote_inbound, "jitter", None)
            if jitter is not None:
                self.metrics.jitter_ms = round(max(0.0, float(jitter) * 1000.0), 2)
        if rtt_s is None and pair is not None:
            value = getattr(pair, "currentRoundTripTime", None)
            if value is not None:
                rtt_s = float(value)
        if rtt_s is not None:
            self.metrics.rtt_ms = round(max(0.0, rtt_s * 1000.0), 2)
        self.metrics.quality = classify_quality(
            self.metrics.loss_percent, self.metrics.rtt_ms, self.metrics.jitter_ms
        )
        self.metrics.updated_at = time.time()
        return self.metrics.to_dict()

    # ---------------------------------------------------------------- relatório
    def to_admin_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "device_type": self.device_type,
            "browser": self.browser,
            "os": self.os,
            "ip": self.ip,
            "created_at": self.created_at,
            "connected_at": self.connected_at,
            "state": self.state,
            "playing": self.playing,
            "metrics": self.metrics.to_dict(),
            "frames_sent": self.track.frames_received,
            "queue_dropped": self.track.frames_dropped,
            "stream_quality": {
                "label": self.quality_descriptor.get("label"),
                "bitrate_kbps": self.quality_descriptor.get("bitrate_kbps"),
                "channels": self.quality_descriptor.get("channels"),
                "ptime_ms": self.quality_descriptor.get("ptime_ms"),
            },
            "playback_buffer_ms": self.playback_buffer_ms,
        }

    # ---------------------------------------------------------------- limpeza
    async def close(
        self,
        *,
        reason: str = "Conexão encerrada.",
        code: str = "closed",
        notify_client: bool = True,
        ws_code: int = 1000,
    ) -> None:
        """Encerra a sessão de forma idempotente, liberando pc, faixa, assinatura e fila."""
        if self._closed or self._closing:
            return
        self._closing = True
        self._cancel_grace()
        try:
            if notify_client:
                await self.send_json({"type": "disconnected", "code": code, "reason": reason})
            try:
                await asyncio.wait_for(self._ws.close(code=ws_code), timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            try:
                self.track.stop()
            except Exception:  # noqa: BLE001
                log.debug("Falha ao parar faixa da sessão %s", self.id, exc_info=True)
            try:
                await asyncio.wait_for(self.pc.close(), timeout=3.0)
            except Exception:  # noqa: BLE001
                log.warning("pc.close() demorou ou falhou na sessão %s", self.id, exc_info=True)
        finally:
            self.state = "closed"
            self._closed = True
            self._closing = False
            if self._fail_task is not None and self._fail_task is not asyncio.current_task():
                self._fail_task.cancel()
            self.manager.remove_session(self.id)

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def wait_closed_quietly(self) -> None:
        """Cancela tarefas auxiliares pendentes (usado em testes/shutdown)."""
        task = self._fail_task
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=1.0)
