"""Gerenciador de transmissão: captura, sessões WebRTC, sinalização e eventos do painel.

Responsabilidades:
- iniciar/parar a transmissão e trocar a fonte de áudio (com pré-visualização de VU);
- abrir/fechar sessões de clientes e cuidar da sinalização WebSocket (oferta/resposta/ICE);
- coletar métricas reais de cada cliente (RTCP RR, REMB, candidatos ICE);
- publicar eventos para o painel administrativo (status, clientes, VU, dispositivos, rede);
- recuperar automaticamente a captura em caso de falha, com backoff exponencial.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
import time
import uuid
from collections.abc import Callable

from starlette.websockets import WebSocket, WebSocketDisconnect

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.audio.base import CaptureStream, DeviceInfo
from audio_network_stream.audio.devices import DeviceManager, DeviceWatcher
from audio_network_stream.audio.pipeline import AudioHub
from audio_network_stream.config.settings import (
    FIXED_PROFILES,
    ConfigStore,
    QualityProfile,
    resolve_quality,
)
from audio_network_stream.network.interfaces import NetworkSnapshot
from audio_network_stream.streaming.opus import (
    OpusSettings,
    describe_profile,
    install_opus_patch,
)
from audio_network_stream.streaming.session import ClientSession, client_identity
from audio_network_stream.streaming.track import HubAudioTrack

log = logging.getLogger("ans.streaming.manager")

MAX_OFFER_BYTES = 60_000
MAX_SIGNAL_MESSAGE_BYTES = 16_384
MAX_PENDING_SIGNALING = 8


def profile_key(profile: QualityProfile) -> tuple:
    return (
        profile.bitrate_kbps,
        profile.channels,
        profile.sample_rate,
        profile.ptime_ms,
        profile.fec,
        profile.application,
        profile.vbr,
    )


class AdminSubscriber:
    """Fila de eventos de um painel administrativo conectado via WebSocket."""

    __slots__ = ("queue", "dropped")

    def __init__(self, maxsize: int = 300) -> None:
        self.queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def push(self, message: dict) -> None:
        try:
            self.queue.put_nowait(message)
            return
        except asyncio.QueueFull:
            pass
        if message.get("type") == "vu":
            # VU é descartável: nunca empurra para fora eventos de estado.
            self.dropped += 1
            return
        try:
            self.queue.get_nowait()
            self.dropped += 1
        except asyncio.QueueEmpty:
            pass
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            self.dropped += 1


class StreamManager:
    """Orquestra captura, pipeline e sessões. Deve ser usado na thread do event loop."""

    CAPTURE_RETRY_MAX_S = 10.0
    _TERMINAL_CLIENT_CODES = {"removed", "limit_reached"}

    def __init__(
        self,
        config: ConfigStore,
        devices: DeviceManager,
        hub: AudioHub,
        *,
        platform: str | None = None,
        on_state_change: Callable[[], None] | None = None,
        log_file: str = "",
        device_poll_interval: float = 2.0,
        stats_interval: float = 2.0,
        vu_interval: float = 0.05,
        idle_timeout: float = 300.0,
        disconnect_grace: float = 10.0,
        max_pending_signaling: int = MAX_PENDING_SIGNALING,
    ) -> None:
        self.config = config
        self.devices = devices
        self.hub = hub
        self.platform = platform or sys.platform
        self.on_state_change = on_state_change
        self.log_file = log_file
        self.device_poll_interval = float(device_poll_interval)
        self.stats_interval = float(stats_interval)
        self.vu_interval = float(vu_interval)
        self.idle_timeout = float(idle_timeout)
        self.disconnect_grace = float(disconnect_grace)
        self.max_pending_signaling = int(max_pending_signaling)

        self._sessions: dict[str, ClientSession] = {}
        self._pending = 0
        self._admin_subs: set[AdminSubscriber] = set()
        self._network: NetworkSnapshot | None = None
        self._streaming = False
        self._stream_started_at: float | None = None
        self._capture: CaptureStream | None = None
        self._capture_generation = 0
        self._capture_device: DeviceInfo | None = None  # dispositivo efetivamente aberto
        self._device: DeviceInfo | None = None  # dispositivo selecionado (mesmo se a captura falhar)
        self._capture_error = ""
        self._capture_profile_key: tuple | None = None
        self._sessions_profile_key = profile_key(resolve_quality(config.settings.quality))
        self._retry_task: asyncio.Task | None = None
        self._pending_devices: list[DeviceInfo] | None = None
        self._devices_task: asyncio.Task | None = None
        self._clients_notify_task: asyncio.Task | None = None
        self._clients_dirty = False
        self._initial_task: asyncio.Task | None = None
        self._stats_task: asyncio.Task | None = None
        self._admin_task: asyncio.Task | None = None
        self._device_watcher: DeviceWatcher | None = None
        self._lifecycle_lock: asyncio.Lock | None = None
        self._capture_lock: asyncio.Lock | None = None
        self._started = False
        self._stopping = False
        self.loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ ciclo
    async def start(self) -> None:
        if self._started:
            return
        self.loop = asyncio.get_running_loop()
        self._lifecycle_lock = asyncio.Lock()
        self._capture_lock = asyncio.Lock()
        install_opus_patch()
        self._stopping = False
        self._started = True
        self._stats_task = asyncio.create_task(self._stats_loop(), name="ans-stats")
        self._admin_task = asyncio.create_task(self._admin_loop(), name="ans-admin-vu")
        self._device_watcher = DeviceWatcher(
            self.devices, self._on_devices_changed_thread, interval=self.device_poll_interval
        )
        self._device_watcher.start()
        self._initial_task = asyncio.create_task(self._initial_setup(), name="ans-initial-setup")

    async def wait_ready(self) -> None:
        """Aguarda a configuração inicial (enumeração de dispositivos, retomada)."""
        task = self._initial_task
        if task is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(task)

    async def stop(self) -> None:
        """Encerra tudo: sessões, captura, tarefas e monitores (idempotente)."""
        if not self._started:
            return
        self._stopping = True
        self._started = False
        self._cancel_retry()
        if self._device_watcher is not None:
            await asyncio.to_thread(self._device_watcher.stop)
            self._device_watcher = None
        for task in (self._initial_task, self._stats_task, self._admin_task, self._devices_task, self._clients_notify_task):
            if task is not None and not task.done():
                task.cancel()
        await self.close_all_sessions(
            reason="O transmissor foi encerrado.", code="server_shutdown", ws_code=1001
        )
        with contextlib.suppress(Exception):
            await self._stop_capture()
        self.hub.set_streaming(False)
        self._streaming = False
        self.hub.vu.reset(active=False)
        for task in (self._initial_task, self._stats_task, self._admin_task, self._devices_task, self._clients_notify_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._initial_task = self._stats_task = self._admin_task = None
        self._devices_task = self._clients_notify_task = None
        self._stopping = False

    # ------------------------------------------------------------------ estado
    def _settings(self):
        return self.config.settings

    def stream_status(self) -> dict:
        profile = self.hub.profile
        if self._streaming:
            state = "live" if self._capture is not None else "reconnecting"
        elif self._capture_error and self._capture is None and self._device is not None:
            state = "capture_error"
        else:
            state = "stopped"
        device = self._device or self._capture_device
        return {
            "state": state,
            "streaming": self._streaming,
            "device": device.to_dict() if device else None,
            "error": self._capture_error or None,
            "quality": describe_profile(profile),
            "started_at": self._stream_started_at,
            "clients": len(self._sessions),
            "capture_active": self._capture is not None,
            "capture_retrying": self._retry_task is not None and not self._retry_task.done(),
            "vu_preview": bool(self._settings().audio.vu_preview_when_idle),
        }

    def snapshot(self) -> dict:
        settings = self._settings()
        profile = resolve_quality(settings.quality)
        return {
            "type": "snapshot",
            "app": {"name": APP_NAME, "version": __version__, "platform": self.platform},
            "stream": self.stream_status(),
            "clients": [s.to_admin_dict() for s in self._sessions.values()],
            "devices": [d.to_dict() for d in self.devices.devices],
            "device_errors": self.devices.errors,
            "network": self._network.to_dict() if self._network else None,
            "settings": settings.public_dict(),
            "quality": describe_profile(profile),
            "fixed_profiles": {key: describe_profile(value) for key, value in FIXED_PROFILES.items()},
            "vu": self.hub.vu.snapshot(),
            "log_file": self.log_file,
        }

    def _emit_state_change(self) -> None:
        if self.on_state_change is None:
            return
        try:
            self.on_state_change()
        except Exception:  # noqa: BLE001
            log.exception("Erro no callback de mudança de estado")

    # ------------------------------------------------------------------ eventos
    def _call_soon(self, callback, *args) -> None:  # noqa: ANN001
        loop = self.loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            pass

    def broadcast_admin(self, message: dict) -> None:
        for sub in list(self._admin_subs):
            sub.push(message)

    def broadcast_admin_threadsafe(self, message: dict) -> None:
        self._call_soon(self.broadcast_admin, message)

    def _broadcast_status(self) -> None:
        self.broadcast_admin({"type": "status", "stream": self.stream_status()})

    def _broadcast_devices(self, devices: list[DeviceInfo] | None = None) -> None:
        if devices is None:
            devices = self.devices.devices
        self.broadcast_admin(
            {
                "type": "devices",
                "devices": [d.to_dict() for d in devices],
                "errors": self.devices.errors,
            }
        )

    def set_network_snapshot(self, snapshot: NetworkSnapshot) -> None:
        self._network = snapshot
        snapshot_dict = snapshot.to_dict()
        for sub in list(self._admin_subs):
            sub.push({"type": "network", "network": snapshot_dict})

    # ------------------------------------------------------------- notificações
    def notify_clients_changed(self) -> None:
        self._clients_dirty = True
        if self._clients_notify_task is None or self._clients_notify_task.done():
            self._clients_notify_task = asyncio.create_task(
                self._clients_notify_loop(), name="ans-clients-notify"
            )

    async def _clients_notify_loop(self) -> None:
        while self._clients_dirty:
            self._clients_dirty = False
            try:
                await self._broadcast_clients()
            except Exception:  # noqa: BLE001
                log.exception("Erro ao publicar lista de clientes")

    async def _broadcast_clients(self) -> None:
        clients = [s.to_admin_dict() for s in self._sessions.values()]
        self.broadcast_admin({"type": "clients", "clients": clients, "count": len(clients)})

    def _notify_stream_state(self) -> None:
        status = self.stream_status()
        payload = {
            "type": "stream_state",
            "streaming": self._streaming,
            "state": status["state"],
            "quality": status["quality"],
            "error": status["error"],
        }
        for session in list(self._sessions.values()):
            asyncio.create_task(session.send_json(payload))

    # ------------------------------------------------------------ loop de VU
    async def _admin_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.vu_interval)
                if not self._admin_subs:
                    continue
                message = {"type": "vu", **self.hub.vu.snapshot()}
                for sub in list(self._admin_subs):
                    sub.push(message)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Erro no loop de VU")

    # ---------------------------------------------------------- loop de métricas
    async def _stats_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.stats_interval)
                sessions = list(self._sessions.values())
                if not sessions:
                    continue
                for session in sessions:
                    if session.is_closed:
                        continue
                    try:
                        metrics = await session.collect_stats()
                    except Exception:  # noqa: BLE001
                        log.debug("Falha ao coletar métricas de %s", session.id, exc_info=True)
                        continue
                    asyncio.create_task(
                        session.send_json(
                            {
                                "type": "stats",
                                "metrics": metrics,
                                "session_id": session.id,
                                "clients": len(self._sessions),
                            }
                        )
                    )
                self.notify_clients_changed()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Erro no loop de métricas")

    # -------------------------------------------------------------- captura
    def _stop_capture_sync(self) -> None:
        capture = self._capture
        self._capture = None
        if capture is not None:
            try:
                capture.stop()
            except Exception:  # noqa: BLE001
                log.exception("Erro ao encerrar a captura de áudio")

    def _replace_capture_sync(
        self, device: DeviceInfo, profile: QualityProfile, generation: int
    ) -> tuple[CaptureStream | None, str]:
        self._stop_capture_sync()
        try:
            capture = self.devices.open_capture(
                device, profile.sample_rate, profile.channels, chunk_ms=10
            )
        except Exception as exc:  # noqa: BLE001
            return None, str(exc)
        error_logged = False

        def on_audio(pcm: bytes) -> None:
            nonlocal error_logged
            if generation != self._capture_generation:
                return
            try:
                self.hub.on_pcm(pcm, capture.actual_sample_rate, capture.actual_channels)
            except Exception as exc:  # noqa: BLE001
                if not error_logged:
                    error_logged = True
                    log.exception("Erro processando áudio capturado: %s", exc)

        def on_error(err: Exception) -> None:
            if generation != self._capture_generation:
                return
            self._call_soon(self._on_capture_error, generation, str(err))

        try:
            capture.start(on_audio, on_error)
        except Exception as exc:  # noqa: BLE001
            with contextlib.suppress(Exception):
                capture.stop()
            return None, str(exc)
        return capture, ""

    async def _start_capture(self, device: DeviceInfo, profile: QualityProfile) -> tuple[bool, str]:
        async with self._capture_lock:  # type: ignore[union-attr]
            self._capture_generation += 1
            generation = self._capture_generation
            capture, error = await asyncio.to_thread(
                self._replace_capture_sync, device, profile, generation
            )
            self._capture = capture
            self._device = device
            if capture is None:
                self._capture_error = error or "falha desconhecida ao abrir a fonte de áudio"
                self._capture_device = None
                self.hub.vu.reset(active=False)
                log.warning("Falha ao iniciar captura de '%s': %s", device.name, self._capture_error)
                return False, self._capture_error
            self._capture_device = device
            self._capture_error = ""
            log.info(
                "Captura ativa: '%s' [%s] %s Hz, %s canal(is) — modo: %s",
                device.name,
                device.backend,
                capture.actual_sample_rate,
                capture.actual_channels,
                "transmitindo" if self._streaming else "pré-visualização do VU",
            )
            return True, ""

    async def _stop_capture(self) -> None:
        async with self._capture_lock:  # type: ignore[union-attr]
            self._capture_generation += 1
            await asyncio.to_thread(self._stop_capture_sync)
            self._capture_device = None

    def _on_capture_error(self, generation: int, message: str) -> None:
        if generation != self._capture_generation:
            return
        self._capture = None
        self._capture_device = None
        self._capture_error = message
        self.hub.vu.reset(active=False)
        log.warning("Captura de áudio interrompida: %s", message)
        self._broadcast_status()
        self._emit_state_change()
        if self._streaming or (
            self._settings().audio.vu_preview_when_idle and self._device is not None
        ):
            self._schedule_retry()

    def _schedule_retry(self) -> None:
        if self._retry_task is not None and not self._retry_task.done():
            return
        self._retry_task = asyncio.create_task(self._capture_retry_loop(), name="ans-capture-retry")

    def _cancel_retry(self) -> None:
        task = self._retry_task
        self._retry_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _capture_retry_loop(self) -> None:
        delay = 1.0
        current = asyncio.current_task()
        try:
            while True:
                await asyncio.sleep(delay)
                async with self._lifecycle_lock:  # type: ignore[union-attr]
                    if self._stopping:
                        return
                    want_capture = self._streaming or (
                        self._settings().audio.vu_preview_when_idle and self._device is not None
                    )
                    if not want_capture:
                        return
                    if self._capture is not None:
                        return
                    try:
                        await asyncio.to_thread(self.devices.refresh)
                    except Exception:  # noqa: BLE001
                        log.debug("Falha ao atualizar dispositivos durante retry", exc_info=True)
                    device = self.devices.resolve(self._settings().audio.device_id) or self._device
                    if device is None:
                        delay = min(delay * 2, self.CAPTURE_RETRY_MAX_S)
                        continue
                    profile = resolve_quality(self._settings().quality)
                    if profile_key(profile) != profile_key(self.hub.profile):
                        # A configuração mudou durante a falha: reconfigura o pipeline.
                        await self._stop_capture()
                        self.hub.configure(profile)
                    ok, _ = await self._start_capture(device, profile)
                    if ok:
                        self._capture_profile_key = profile_key(profile)
                        log.info("Captura restabelecida automaticamente com '%s'", device.name)
                        self._broadcast_status()
                        self.notify_clients_changed()
                        self._emit_state_change()
                        return
                    delay = min(delay * 2, self.CAPTURE_RETRY_MAX_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Erro inesperado no retry de captura")
        finally:
            if self._retry_task is current:
                self._retry_task = None

    # --------------------------------------------------------------- setup inicial
    async def _initial_setup(self) -> None:
        try:
            await asyncio.to_thread(self.devices.refresh)
            self._broadcast_devices()
            settings = self._settings()
            if settings.audio.resume_stream_on_start and self.config.stream_was_running:
                target = settings.audio.device_id or self.config.last_stream_device_id
                log.info("Retomando transmissão anterior (fonte: %s)", target or "padrão")
                result = await self.start_stream(target or None)
                if not result.get("ok"):
                    log.warning("Não foi possível retomar a transmissão: %s", result.get("error"))
                return
            device = self.devices.resolve(settings.audio.device_id)
            if device is None:
                self._capture_error = "Nenhum dispositivo de áudio disponível no sistema."
                self._broadcast_status()
                return
            self._device = device
            if settings.audio.vu_preview_when_idle:
                profile = resolve_quality(settings.quality)
                ok, _ = await self._start_capture(device, profile)
                if ok:
                    self._capture_profile_key = profile_key(profile)
                else:
                    self._schedule_retry()
            self._broadcast_status()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Erro na configuração inicial")

    # ------------------------------------------------------------ transmissão
    async def start_stream(self, device_id: str | None = None) -> dict:
        """Inicia (ou retoma) a transmissão. Devolve ``{"ok": bool, ...}``."""
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            self._stopping = False
            self._cancel_retry()
            if device_id:
                self.config.settings.audio.device_id = device_id
            if not self.devices.devices:
                await asyncio.to_thread(self.devices.refresh)
            preferred = self._settings().audio.device_id or self.config.last_stream_device_id
            device = self.devices.resolve(preferred)
            if device is None:
                message = "Nenhum dispositivo de áudio disponível no sistema."
                self._capture_error = message
                self._broadcast_status()
                self._emit_state_change()
                return {"ok": False, "error": message}

            profile = resolve_quality(self._settings().quality)
            new_key = profile_key(profile)
            reconfigure = profile_key(self.hub.profile) != new_key
            sessions_outdated = bool(self._sessions) and self._sessions_profile_key != new_key

            if reconfigure:
                # Para de alimentar clientes antigos, fecha sessões com formato antigo e reconfigura.
                self._streaming = False
                self.hub.set_streaming(False)
                if sessions_outdated:
                    await self.close_all_sessions(
                        reason="A configuração de qualidade foi alterada. Reconectando…",
                        code="settings_changed",
                        ws_code=4010,
                    )
                self.hub.configure(profile)
            elif sessions_outdated and self._sessions:
                await self.close_all_sessions(
                    reason="A configuração de qualidade foi alterada. Reconectando…",
                    code="settings_changed",
                    ws_code=4010,
                )

            need_capture = (
                self._capture is None
                or self._device is None
                or self._device.id != device.id
                or self._capture_profile_key != new_key
            )
            if need_capture:
                ok, error = await self._start_capture(device, profile)
                if not ok:
                    self._streaming = False
                    self.hub.set_streaming(False)
                    self._stream_started_at = None
                    self._capture_error = error
                    self._broadcast_status()
                    self.notify_clients_changed()
                    self._emit_state_change()
                    return {
                        "ok": False,
                        "error": f"Não foi possível capturar de '{device.name}': {error}",
                    }
                self._capture_profile_key = new_key
            else:
                self._device = device
                self._capture_error = ""

            self._sessions_profile_key = new_key
            self._streaming = True
            self._stream_started_at = time.time()
            self.hub.set_streaming(True)

            self.config.last_stream_device_id = device.id
            self.config.stream_was_running = True
            self.config.settings.audio.device_id = device.id
            with contextlib.suppress(Exception):
                self.config.save()

            log.info(
                "Transmissão iniciada: fonte='%s', perfil=%s (%s kbps, %s canal(is), %s ms)",
                device.name,
                profile.label,
                profile.bitrate_kbps,
                profile.channels,
                profile.ptime_ms,
            )
            self._broadcast_status()
            self._notify_stream_state()
            self.notify_clients_changed()
            self._emit_state_change()
            return {"ok": True, "stream": self.stream_status()}

    async def stop_stream(self) -> dict:
        """Interrompe a transmissão. Clientes permanecem em espera e retomam juntos."""
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            self._cancel_retry()
            was_streaming = self._streaming
            self._streaming = False
            self._stream_started_at = None
            self.hub.set_streaming(False)
            self.hub.reset_buffers()
            self.config.stream_was_running = False
            with contextlib.suppress(Exception):
                self.config.save()
            settings = self._settings()
            if not (settings.audio.vu_preview_when_idle and self._device is not None):
                await self._stop_capture()
                self.hub.vu.reset(active=False)
            elif self._capture is None and self._device is not None:
                # Captura caiu enquanto transmitia; retoma apenas o preview.
                self._schedule_retry()
            if was_streaming:
                log.info("Transmissão interrompida")
            self._broadcast_status()
            self._notify_stream_state()
            self.notify_clients_changed()
            self._emit_state_change()
            return {"ok": True, "stream": self.stream_status()}

    async def select_device(self, device_id: str) -> dict:
        """Seleciona a fonte de áudio. Se houver captura ativa (ou preview), troca na hora."""
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            device = self.devices.get(device_id)
            if device is None:
                await asyncio.to_thread(self.devices.refresh)
                device = self.devices.get(device_id)
            if device is None:
                return {"ok": False, "error": "Dispositivo de áudio não encontrado."}
            self._cancel_retry()
            self.config.settings.audio.device_id = device.id
            with contextlib.suppress(Exception):
                self.config.save()
            settings = self._settings()
            profile = resolve_quality(settings.quality)
            want_capture = (
                self._streaming
                or settings.audio.vu_preview_when_idle
                or self._capture is not None
            )
            ok = True
            error = ""
            if want_capture:
                ok, error = await self._start_capture(device, profile)
                if ok:
                    self._capture_profile_key = profile_key(profile)
                else:
                    self._schedule_retry()
            else:
                self._device = device
                self._capture_error = ""
            log.info("Fonte de áudio selecionada: '%s' (%s)", device.name, "ok" if ok else error)
            self._broadcast_status()
            self.notify_clients_changed()
            self._emit_state_change()
            return {
                "ok": ok,
                "error": error or None,
                "device": device.to_dict(),
                "stream": self.stream_status(),
            }

    async def apply_quality_change(self) -> dict:
        """Aplica mudanças de qualidade: reabre sessões e reinicia o pipeline se necessário."""
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            profile = resolve_quality(self._settings().quality)
            new_key = profile_key(profile)
            closed_sessions = 0
            if self._sessions and self._sessions_profile_key != new_key:
                closed_sessions = len(self._sessions)
                await self.close_all_sessions(
                    reason="A configuração de qualidade foi alterada. Reconectando…",
                    code="settings_changed",
                    ws_code=4010,
                )
            self._sessions_profile_key = new_key
            structural = profile_key(self.hub.profile) != new_key
            if not structural and self._capture_profile_key == new_key:
                # Só mudou o hint de buffer de reprodução (ou nada estrutural).
                self._broadcast_status()
                return {"ok": True, "reconfigured": False, "closed_sessions": closed_sessions}
            was_streaming = self._streaming
            self._cancel_retry()
            # Pausa a entrega e reabre a captura com o novo formato.
            self.hub.set_streaming(False)
            await self._stop_capture()
            self.hub.configure(profile)
            device = self._device or self.devices.resolve(self._settings().audio.device_id)
            capture_error = ""
            if device is not None and (was_streaming or self._settings().audio.vu_preview_when_idle):
                ok, capture_error = await self._start_capture(device, profile)
                if ok:
                    self._capture_profile_key = new_key
            else:
                self._capture_profile_key = None
            self.hub.set_streaming(was_streaming)
            if was_streaming and self._capture is None and device is not None:
                self._schedule_retry()
            log.info("Qualidade aplicada: %s (%s kbps, %s canal(is), %s ms)", profile.label, profile.bitrate_kbps, profile.channels, profile.ptime_ms)
            self._broadcast_status()
            self._notify_stream_state()
            self.notify_clients_changed()
            self._emit_state_change()
            return {
                "ok": not capture_error,
                "error": capture_error or None,
                "reconfigured": True,
                "closed_sessions": closed_sessions,
                "stream": self.stream_status(),
            }

    # ------------------------------------------------------ mudança de dispositivos
    def _on_devices_changed_thread(self, devices: list[DeviceInfo]) -> None:
        self._pending_devices = devices
        self._call_soon(self._schedule_devices_changed)

    def _schedule_devices_changed(self) -> None:
        if self._devices_task is None or self._devices_task.done():
            self._devices_task = asyncio.create_task(self._devices_loop(), name="ans-devices-change")

    async def _devices_loop(self) -> None:
        while self._pending_devices is not None:
            devices = self._pending_devices
            self._pending_devices = None
            try:
                await self._handle_devices_changed(devices)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Erro processando mudança de dispositivos")

    async def _handle_devices_changed(self, devices: list[DeviceInfo]) -> None:
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            self._broadcast_devices(devices)
            current = self._device
            ids = {d.id for d in devices}
            if current is None:
                return
            if current.id in ids:
                fresh = next(d for d in devices if d.id == current.id)
                if fresh != current:
                    self._device = fresh
                    if self._capture_device is not None and self._capture_device.id == fresh.id:
                        self._capture_device = fresh
                    self._broadcast_status()
                return
            # A fonte atual desapareceu.
            log.warning("A fonte de áudio '%s' foi desconectada.", current.name)
            fallback = self.devices.default_device()
            if fallback is None:
                self.config.settings.audio.device_id = ""
                self.config.last_stream_device_id = ""
                await self._stop_capture()
                self.hub.vu.reset(active=False)
                self._device = None
                self._capture_profile_key = None
                if self._streaming:
                    self._capture_error = "Nenhum dispositivo de áudio disponível no sistema."
                    self._schedule_retry()
                self._broadcast_status()
                self.notify_clients_changed()
                self._emit_state_change()
                return
            log.info("Alternando automaticamente para '%s'.", fallback.name)
            self.config.settings.audio.device_id = fallback.id
            with contextlib.suppress(Exception):
                self.config.save()
            profile = resolve_quality(self._settings().quality)
            if self._streaming or self._settings().audio.vu_preview_when_idle:
                self._cancel_retry()
                ok, _ = await self._start_capture(fallback, profile)
                if ok:
                    self._capture_profile_key = profile_key(profile)
                    self._broadcast_status()
                else:
                    self._schedule_retry()
            else:
                self._device = fallback
                self._broadcast_status()
            self.notify_clients_changed()
            self._emit_state_change()

    async def apply_audio_preferences(self) -> dict:
        """Aplica preferências de áudio (ex.: VU em repouso) sem transmissão ativa."""
        async with self._lifecycle_lock:  # type: ignore[union-attr]
            if self._streaming:
                return {"ok": True, "stream": self.stream_status()}
            audio = self._settings().audio
            if audio.vu_preview_when_idle:
                if self._capture is None:
                    if not self.devices.devices:
                        await asyncio.to_thread(self.devices.refresh)
                    device = self._device or self.devices.resolve(audio.device_id)
                    if device is None:
                        self._capture_error = "Nenhum dispositivo de áudio disponível no sistema."
                        self._broadcast_status()
                        return {"ok": False, "error": self._capture_error, "stream": self.stream_status()}
                    self._cancel_retry()
                    profile = resolve_quality(self._settings().quality)
                    ok, error = await self._start_capture(device, profile)
                    if ok:
                        self._capture_profile_key = profile_key(profile)
                    else:
                        self._schedule_retry()
                        self._broadcast_status()
                        return {"ok": False, "error": error, "stream": self.stream_status()}
            else:
                self._cancel_retry()
                await self._stop_capture()
                self.hub.vu.reset(active=False)
            self._broadcast_status()
            self.notify_clients_changed()
            self._emit_state_change()
            return {"ok": True, "stream": self.stream_status()}

    # ----------------------------------------------------------- clientes/sessões
    @property
    def sessions(self) -> list[ClientSession]:
        return list(self._sessions.values())

    @property
    def device_id(self) -> str:
        """ID da fonte de áudio selecionada no momento (vazio se nenhuma)."""
        return self._device.id if self._device is not None else ""

    @property
    def streaming(self) -> bool:
        return self._streaming

    async def refresh_devices_now(self) -> dict:
        """Reenumera as fontes de áudio sob demanda (botão Atualizar do painel)."""
        changed, devices = await asyncio.to_thread(self.devices.refresh)
        if changed:
            # Reaproveita o fluxo de mudança (fallback se a fonte atual sumiu etc.).
            self._pending_devices = devices
            self._schedule_devices_changed()
        self._broadcast_devices(devices)
        self._broadcast_status()
        return {
            "ok": True,
            "changed": changed,
            "devices": [d.to_dict() for d in devices],
            "errors": self.devices.errors,
        }

    def broadcast_to_clients(self, payload: dict) -> None:
        for session in list(self._sessions.values()):
            asyncio.create_task(session.send_json(payload))

    def remove_session(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            log.info("Sessão encerrada: %s (%s) — sessão %s", session.name, session.ip, session.id)
            self.notify_clients_changed()
            self._broadcast_status()
            self._emit_state_change()

    async def close_all_sessions(
        self, *, reason: str, code: str, ws_code: int = 4001, notify_client: bool = True
    ) -> None:
        sessions = list(self._sessions.values())
        if not sessions:
            return
        log.info("Encerrando %d sessão(ões): %s", len(sessions), reason)
        await asyncio.gather(
            *(
                s.close(reason=reason, code=code, notify_client=notify_client, ws_code=ws_code)
                for s in sessions
            ),
            return_exceptions=True,
        )

    async def disconnect_client(self, session_id: str) -> bool:
        """Desconecta um cliente individualmente (ação do painel)."""
        session = self._sessions.get(session_id)
        if session is None:
            return False
        log.info("Desconectando cliente %s (%s) a pedido do transmissor", session.name, session.ip)
        await session.close(
            reason="Você foi desconectado pelo transmissor.",
            code="removed",
            ws_code=4001,
        )
        return True

    # ------------------------------------------------------------- sinalização WS
    async def _reject_signal(self, ws: WebSocket, code: str, message: str, ws_code: int) -> None:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "code": code, "message": message})
        with contextlib.suppress(Exception):
            await ws.close(code=ws_code)

    async def handle_signaling(self, ws: WebSocket) -> None:
        """Endpoint WebSocket de sinalização de um cliente."""
        ip = ws.client.host if ws.client else "desconhecido"
        await ws.accept()
        session: ClientSession | None = None
        reserved = False
        try:
            if not self._streaming:
                await self._reject_signal(
                    ws,
                    "stream_stopped",
                    "A transmissão está parada no momento. Aguardando o transmissor.",
                    4004,
                )
                return
            max_clients = int(self._settings().security.max_clients)
            if len(self._sessions) + self._pending >= max_clients:
                await self._reject_signal(
                    ws,
                    "limit_reached",
                    f"O limite de {max_clients} clientes conectados foi atingido.",
                    4003,
                )
                return
            if self._pending >= self.max_pending_signaling:
                await self._reject_signal(
                    ws, "busy", "Muitas conexões sendo negociadas ao mesmo tempo. Tente novamente.", 4029
                )
                return
            self._pending += 1
            reserved = True
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
            except TimeoutError:
                await self._reject_signal(ws, "bad_offer", "Tempo esgotado aguardando a oferta SDP.", 4408)
                return
            except WebSocketDisconnect:
                return
            if len(raw) > MAX_OFFER_BYTES:
                await self._reject_signal(ws, "bad_offer", "Oferta SDP muito grande.", 4400)
                return
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                await self._reject_signal(ws, "bad_offer", "Mensagem inicial inválida.", 4400)
                return
            if (
                not isinstance(msg, dict)
                or msg.get("type") != "offer"
                or not isinstance(msg.get("sdp"), str)
                or not msg["sdp"].strip()
            ):
                await self._reject_signal(ws, "bad_offer", "Esperada uma oferta SDP (type='offer').", 4400)
                return
            if len(msg["sdp"]) > MAX_OFFER_BYTES:
                await self._reject_signal(ws, "bad_offer", "Oferta SDP muito grande.", 4400)
                return
            if not self._streaming:
                await self._reject_signal(
                    ws, "stream_stopped", "A transmissão foi parada. Aguardando o transmissor.", 4004
                )
                return
            if len(self._sessions) + self._pending > max_clients:
                await self._reject_signal(
                    ws,
                    "limit_reached",
                    f"O limite de {max_clients} clientes conectados foi atingido.",
                    4003,
                )
                return

            identity = client_identity(msg.get("client"))
            profile = resolve_quality(self._settings().quality)
            opus_settings = OpusSettings.from_profile(profile)
            sid = uuid.uuid4().hex[:12]
            track = HubAudioTrack(self.hub, opus_settings, sid)
            session = ClientSession(
                self,
                ip=ip,
                ws=ws,
                identity=identity,
                track=track,
                opus_settings=opus_settings,
                playback_buffer_ms=profile.playback_buffer_ms,
                quality_descriptor=describe_profile(profile),
                session_id=sid,
            )
            try:
                answer_sdp = await asyncio.wait_for(session.negotiate(msg["sdp"]), timeout=15.0)
            except Exception as exc:  # noqa: BLE001
                log.warning("Negociação WebRTC falhou para %s (%s): %s", identity["name"], ip, exc)
                await session.close(
                    reason="Não foi possível negociar a conexão de áudio.",
                    code="bad_offer",
                    notify_client=False,
                    ws_code=4400,
                )
                session = None
                return

            self._sessions[sid] = session
            self._pending -= 1
            reserved = False
            sent = await session.send_json(
                {
                    "type": "answer",
                    "sdp": answer_sdp,
                    "session_id": sid,
                    "config": {
                        "station_name": self._settings().station_name,
                        "quality": describe_profile(profile),
                        "playback_buffer_ms": profile.playback_buffer_ms,
                        "streaming": self._streaming,
                        "idle_timeout_s": self.idle_timeout,
                        "server_version": __version__,
                    },
                }
            )
            if not sent:
                return
            log.info(
                "Sessão WebRTC criada: %s (%s; %s; %s) de %s — sessão %s",
                identity["name"], identity["browser"], identity["os"], identity["device_type"], ip, sid,
            )
            self.notify_clients_changed()
            self._broadcast_status()
            self._emit_state_change()

            bad_messages = 0
            while True:
                try:
                    text = await asyncio.wait_for(ws.receive_text(), timeout=self.idle_timeout)
                except TimeoutError:
                    log.info("Sessão %s encerrada por inatividade", sid)
                    if not session.is_closed:
                        await session.close(
                            reason="Sessão encerrada por inatividade.",
                            code="idle_timeout",
                            ws_code=4008,
                        )
                    session = None
                    break
                if len(text) > MAX_SIGNAL_MESSAGE_BYTES:
                    bad_messages += 1
                    if bad_messages > 10:
                        await session.close(reason="Mensagens inválidas.", code="bad_message", ws_code=1008)
                        session = None
                        break
                    continue
                try:
                    data = json.loads(text)
                except (ValueError, TypeError):
                    bad_messages += 1
                    if bad_messages > 10:
                        await session.close(reason="Mensagens inválidas.", code="bad_message", ws_code=1008)
                        session = None
                        break
                    continue
                if not isinstance(data, dict):
                    continue
                mtype = data.get("type")
                if mtype == "ice":
                    await session.add_remote_candidate(data)
                elif mtype == "state":
                    playing = bool(data.get("playing"))
                    if playing != session.playing:
                        session.playing = playing
                        self.notify_clients_changed()
                elif mtype == "ping":
                    await session.send_json({"type": "pong", "t": data.get("t")})
                elif mtype == "bye":
                    await session.close(
                        reason="Cliente encerrou a reprodução.", code="bye", notify_client=False
                    )
                    session = None
                    break
                elif mtype == "renegotiate_request":
                    # Reservado para evolução do protocolo; ignorado por segurança.
                    log.debug("Mensagem renegotiate_request ignorada (sessão %s)", sid)
                else:
                    log.debug("Mensagem desconhecida do cliente %s: %s", sid, str(mtype)[:32])
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            log.exception("Erro inesperado na sinalização WebRTC (sessão %s)", session.id if session else "-")
            if session is not None and not session.is_closed:
                with contextlib.suppress(Exception):
                    await session.send_json(
                        {"type": "error", "code": "internal_error", "message": "Erro interno no transmissor."}
                    )
        finally:
            if reserved:
                self._pending = max(0, self._pending - 1)
            if session is not None:
                if not session.is_closed:
                    await session.close(
                        reason="Conexão encerrada.", code="connection_closed", notify_client=False
                    )
                else:
                    self._sessions.pop(session.id, None)

    # ------------------------------------------------------------- painel admin WS
    async def handle_admin(self, ws: WebSocket) -> None:
        """Endpoint WebSocket do painel: envia snapshot e depois eventos em tempo real."""
        await ws.accept()
        sub = AdminSubscriber()
        self._admin_subs.add(sub)
        sender_task: asyncio.Task | None = None
        receiver_task: asyncio.Task | None = None
        try:
            await ws.send_json(self.snapshot())

            async def sender() -> None:
                while True:
                    message = await sub.queue.get()
                    await ws.send_json(message)

            async def receiver() -> None:
                while True:
                    text = await ws.receive_text()
                    if len(text) > 1024:
                        continue
                    # Painel é somente leitura via WS (comandos usam a API REST);
                    # mensagens recebidas servem apenas para detectar desconexão.

            sender_task = asyncio.create_task(sender(), name="ans-admin-sender")
            receiver_task = asyncio.create_task(receiver(), name="ans-admin-receiver")
            done, _pending = await asyncio.wait(
                {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    task.result()
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            log.debug("Painel administrativo desconectado: %s", exc)
        finally:
            self._admin_subs.discard(sub)
            for task in (sender_task, receiver_task):
                if task is not None and not task.done():
                    task.cancel()
            for task in (sender_task, receiver_task):
                if task is not None:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            with contextlib.suppress(Exception):
                await ws.close()
