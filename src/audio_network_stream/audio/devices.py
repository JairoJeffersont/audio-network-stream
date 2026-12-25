"""Gerenciamento dos dispositivos de áudio: agrega provedores e detecta mudanças."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

from audio_network_stream.audio.base import (
    CaptureStream,
    DeviceInfo,
    DeviceProvider,
    device_signature,
)

log = logging.getLogger("ans.audio.devices")


def default_providers(platform: str | None = None) -> list[DeviceProvider]:
    """Provedores adequados para a plataforma atual, em ordem de prioridade."""
    platform = platform or sys.platform
    if platform == "win32":
        from audio_network_stream.audio.portaudio import SoundDeviceProvider  # noqa: PLC0415
        from audio_network_stream.audio.windows_loopback import WasapiLoopbackProvider  # noqa: PLC0415

        return [SoundDeviceProvider(platform=platform), WasapiLoopbackProvider(platform=platform)]
    if platform.startswith("linux"):
        from audio_network_stream.audio.portaudio import SoundDeviceProvider  # noqa: PLC0415
        from audio_network_stream.audio.pulse import PulseProvider  # noqa: PLC0415

        pulse = PulseProvider(platform=platform)
        if pulse.available():
            return [pulse]
        log.info("PulseAudio/PipeWire não disponível; usando PortAudio (ALSA) como fallback.")
        return [SoundDeviceProvider(platform=platform)]
    from audio_network_stream.audio.portaudio import SoundDeviceProvider  # noqa: PLC0415

    return [SoundDeviceProvider(platform=platform)]


class DeviceManager:
    """Lista dispositivos de todos os provedores e resolve a fonte selecionada."""

    def __init__(
        self,
        providers: list[DeviceProvider] | None = None,
        platform: str | None = None,
    ) -> None:
        self.providers: list[DeviceProvider] = (
            list(providers) if providers is not None else default_providers(platform)
        )
        self._lock = threading.Lock()
        self._devices: list[DeviceInfo] = []
        self._signature: tuple = ()
        self._errors: dict[str, str] = {}
        self._refreshed = False

    @property
    def devices(self) -> list[DeviceInfo]:
        with self._lock:
            return list(self._devices)

    @property
    def errors(self) -> dict[str, str]:
        with self._lock:
            return dict(self._errors)

    def refresh(self) -> tuple[bool, list[DeviceInfo]]:
        """Reenumera os dispositivos. Devolve ``(mudou, lista_atual)``."""
        collected: list[DeviceInfo] = []
        errors: dict[str, str] = {}
        seen: set[str] = set()
        for provider in self.providers:
            try:
                items = provider.list_devices()
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                errors[provider.name] = message
                previous = self._errors.get(provider.name)
                if previous != message:
                    log.warning("Falha ao enumerar dispositivos (%s): %s", provider.name, message)
                continue
            for item in items:
                if item.id in seen:
                    continue
                seen.add(item.id)
                collected.append(item)
        with self._lock:
            self._errors = errors
            signature = device_signature(collected)
            changed = (not self._refreshed) or signature != self._signature
            self._devices = collected
            self._signature = signature
            self._refreshed = True
            return changed, list(collected)

    def get(self, device_id: str) -> DeviceInfo | None:
        with self._lock:
            for item in self._devices:
                if item.id == device_id:
                    return item
        return None

    def default_device(self) -> DeviceInfo | None:
        """Fonte padrão: entrada padrão do sistema; se não houver, primeiro loopback; senão o primeiro."""
        with self._lock:
            devices = list(self._devices)
        for predicate in (
            lambda d: d.is_default and d.kind == "input",
            lambda d: d.is_default,
            lambda d: d.kind == "input",
            lambda d: d.kind == "loopback",
        ):
            for device in devices:
                if predicate(device):
                    return device
        return devices[0] if devices else None

    def resolve(self, device_id: str = "") -> DeviceInfo | None:
        """Resolve o id escolhido; se vazio/ausente, cai para a fonte padrão."""
        if not self._refreshed:
            self.refresh()
        if device_id:
            found = self.get(device_id)
            if found is not None:
                return found
            log.warning("Dispositivo '%s' não encontrado; usando a fonte padrão.", device_id)
        return self.default_device()

    def provider_for(self, device: DeviceInfo) -> DeviceProvider:
        for provider in self.providers:
            if provider.name == device.backend:
                return provider
        if len(self.providers) == 1:
            return self.providers[0]
        raise LookupError(f"Nenhum provedor para o backend '{device.backend}'")

    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        return self.provider_for(device).open_capture(device, sample_rate, channels, chunk_ms)


class DeviceWatcher:
    """Thread que reenumera dispositivos periodicamente e notifica mudanças."""

    def __init__(
        self,
        manager: DeviceManager,
        on_change: Callable[[list[DeviceInfo]], None],
        interval: float = 2.0,
    ) -> None:
        self.manager = manager
        self.on_change = on_change
        self.interval = float(interval)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll_once(self) -> bool:
        changed, devices = self.manager.refresh()
        if changed:
            try:
                self.on_change(devices)
            except Exception:  # noqa: BLE001
                log.exception("Erro no callback de mudança de dispositivos")
        return changed

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001
                log.exception("Erro inesperado no monitor de dispositivos")

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ans-device-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
