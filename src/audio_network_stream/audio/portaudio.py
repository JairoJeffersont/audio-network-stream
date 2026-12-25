"""Backend PortAudio (``sounddevice``): entradas de áudio no Windows, Linux e macOS."""

from __future__ import annotations

import logging
import queue
import sys
import threading

from audio_network_stream.audio.base import (
    CaptureError,
    CaptureStream,
    DeviceInfo,
    DeviceProvider,
)

log = logging.getLogger("ans.audio.portaudio")


def _load_sounddevice():
    try:
        import sounddevice as sd  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"sounddevice/PortAudio indisponível: {exc}") from exc
    return sd


class SoundDeviceCaptureStream(CaptureStream):
    """Captura de entrada via ``sounddevice.InputStream`` (PortAudio)."""

    def __init__(
        self,
        device: DeviceInfo,
        sample_rate: int = 48000,
        channels: int = 2,
        chunk_ms: int = 10,
        sd_module=None,
    ) -> None:
        super().__init__(device, sample_rate, channels, chunk_ms)
        if not device.id.startswith("portaudio:"):
            raise ValueError("dispositivo não pertence ao backend PortAudio")
        self.device_index = int(device.id.split(":", 1)[1])
        self._sd_module = sd_module
        self._stream = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._error: Exception | None = None
        self._dropped = 0
        self._lock = threading.Lock()

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            log.debug("PortAudio status: %s", status)
        data = bytes(indata)
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            # Mantém a latência baixa: descarta o bloco mais antigo.
            try:
                self._queue.get_nowait()
                self._dropped += 1
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(data)
            except queue.Full:
                pass

    def _finished_callback(self) -> None:
        if not self._stop.is_set():
            self._error = CaptureError("o stream de captura do PortAudio foi encerrado")
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    def start(self, on_audio, on_error) -> None:
        with self._lock:
            if self._stream is not None:
                raise CaptureError("captura já iniciada")
            sd = self._sd_module or _load_sounddevice()
            attempts = [(self.requested_sample_rate, self.requested_channels)]
            native = (int(self.device.sample_rate or 48000), max(1, min(2, int(self.device.channels or 2))))
            if native != attempts[0]:
                attempts.append(native)
            last_exc: Exception | None = None
            for rate, channels in attempts:
                try:
                    stream = sd.InputStream(
                        device=self.device_index,
                        channels=channels,
                        samplerate=rate,
                        dtype="int16",
                        blocksize=max(1, int(rate * self.chunk_ms / 1000)),
                        callback=self._callback,
                        finished_callback=self._finished_callback,
                    )
                    stream.start()
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    continue
                self._stream = stream
                self.actual_sample_rate = rate
                self.actual_channels = channels
                break
            if self._stream is None:
                raise CaptureError(
                    f"Não foi possível abrir '{self.device.name}': {last_exc}"
                ) from last_exc
            self._stop.clear()
            self._reader = threading.Thread(
                target=self._read_loop, args=(on_audio, on_error), name="ans-portaudio-reader", daemon=True
            )
            self._reader.start()

    def _read_loop(self, on_audio, on_error) -> None:
        while not self._stop.is_set():
            try:
                data = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if data is None:
                break
            try:
                on_audio(data)
            except Exception as exc:  # noqa: BLE001
                log.exception("Erro processando áudio capturado")
                self._error = CaptureError(f"erro processando o áudio: {exc}")
                break
        if not self._stop.is_set():
            err = self._error or CaptureError("captura interrompida")
            try:
                on_error(err)
            except Exception:  # noqa: BLE001
                log.exception("Falha no callback de erro da captura")

    def stop(self) -> None:
        with self._lock:
            stream, reader = self._stream, self._reader
            self._stream = None
            self._reader = None
            self._stop.set()
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.5)


class SoundDeviceProvider(DeviceProvider):
    """Enumera dispositivos de entrada via PortAudio (``sounddevice``)."""

    name = "portaudio"

    def __init__(self, platform: str | None = None, sd_module=None) -> None:
        self._platform = platform or sys.platform
        self._sd_module = sd_module

    def _sd(self):
        if self._sd_module is None:
            self._sd_module = _load_sounddevice()
        return self._sd_module

    def _preferred_hostapis(self, hostapis) -> set[int]:  # noqa: ANN001
        names = [str(h.get("name", "")) for h in hostapis]
        if self._platform == "win32":
            for wanted in ("wasapi", "directsound", "mme"):
                chosen = {i for i, n in enumerate(names) if wanted in n.lower()}
                if chosen:
                    return chosen
        elif self._platform.startswith("linux"):
            chosen = {i for i, n in enumerate(names) if "alsa" in n.lower()}
            if chosen:
                return chosen
        return set(range(len(names)))

    def list_devices(self) -> list[DeviceInfo]:
        sd = self._sd()
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        preferred = self._preferred_hostapis(hostapis)
        default_input: int | None = None
        try:
            default_device = sd.default.device
            default_input = int(default_device[0]) if default_device and default_device[0] is not None else None
        except Exception:  # noqa: BLE001
            default_input = None

        def build(indices: set[int]) -> list[DeviceInfo]:
            items: list[DeviceInfo] = []
            for idx, dev in enumerate(devices):
                host_index = int(dev.get("hostapi", 0) or 0)
                if indices and host_index not in indices:
                    continue
                max_in = int(dev.get("max_input_channels", 0) or 0)
                if max_in < 1:
                    continue
                host_name = ""
                if 0 <= host_index < len(hostapis):
                    host_name = str(hostapis[host_index].get("name", ""))
                name = str(dev.get("name", f"Dispositivo {idx}")).strip() or f"Dispositivo {idx}"
                items.append(
                    DeviceInfo(
                        id=f"portaudio:{idx}",
                        name=name,
                        kind="input",
                        backend="portaudio",
                        is_default=(idx == default_input),
                        channels=min(2, max_in),
                        sample_rate=int(dev.get("default_samplerate") or 48000),
                        description=host_name,
                    )
                )
            return items

        items = build(preferred)
        if not items and preferred:
            items = build(set(range(len(hostapis))))
        items.sort(key=lambda d: (0 if d.is_default else 1, d.name.lower()))
        return items

    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        return SoundDeviceCaptureStream(device, sample_rate, channels, chunk_ms, self._sd_module)
