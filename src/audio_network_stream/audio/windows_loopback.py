"""Captura do áudio do sistema no Windows via WASAPI Loopback (PyAudioWPatch).

O ``sounddevice`` não oferece loopback de saída; por isso usamos o pacote
``PyAudioWPatch`` (fork do PyAudio com dispositivos loopback WASAPI). Este módulo
só é importado/ativado em Windows ou em testes com um módulo falso injetado.
"""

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

log = logging.getLogger("ans.audio.wasapi")


def _import_pyaudiowpatch():
    import pyaudiowpatch as pyaudio  # noqa: PLC0415

    return pyaudio


def _device_flag(info: dict, key: str) -> bool:
    value = info.get(key, False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


class WasapiLoopbackCaptureStream(CaptureStream):
    """Captura um endpoint de saída do Windows em modo loopback (WASAPI)."""

    def __init__(
        self,
        device: DeviceInfo,
        sample_rate: int = 48000,
        channels: int = 2,
        chunk_ms: int = 10,
        pa_module=None,
    ) -> None:
        super().__init__(device, sample_rate, channels, chunk_ms)
        if not device.id.startswith("wasapi-loopback:"):
            raise ValueError("dispositivo não pertence ao backend WASAPI loopback")
        self.device_index = int(device.id.split(":", 1)[1])
        self._pa_module = pa_module
        self._pa = None
        self._stream = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._error: Exception | None = None
        self._lock = threading.Lock()

    def _callback(self, in_data, frame_count, time_info, status_flags):  # noqa: ANN001
        if in_data:
            data = bytes(in_data)
            try:
                self._queue.put_nowait(data)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(data)
                except queue.Full:
                    pass
        return (None, self._pa_module.paContinue)

    def _finished_callback(self) -> None:
        if not self._stop.is_set():
            self._error = CaptureError("o stream WASAPI loopback foi encerrado")
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    def _failure_callback(self, exc: Exception) -> None:
        if not self._stop.is_set():
            self._error = CaptureError(f"erro no stream WASAPI loopback: {exc}")
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    def start(self, on_audio, on_error) -> None:
        with self._lock:
            if self._stream is not None:
                raise CaptureError("captura já iniciada")
            pyaudio = self._pa_module or _import_pyaudiowpatch()
            self._pa_module = pyaudio
            try:
                pa = pyaudio.PyAudio()
            except Exception as exc:  # noqa: BLE001
                raise CaptureError(f"não foi possível inicializar o PyAudioWPatch: {exc}") from exc
            self._pa = pa
            try:
                info = pa.get_device_info_by_index(self.device_index)
            except Exception as exc:  # noqa: BLE001
                self._terminate_pa(pa)
                raise CaptureError(f"dispositivo WASAPI loopback inválido: {exc}") from exc
            native_rate = int(info.get("defaultSampleRate") or 48000)
            native_channels = int(info.get("maxInputChannels") or info.get("maxOutputChannels") or 2)
            native_channels = max(1, native_channels)
            attempts = [(native_rate, native_channels)]
            if (self.requested_sample_rate, self.requested_channels) != attempts[0]:
                attempts.append((self.requested_sample_rate, self.requested_channels))
            last_exc: Exception | None = None
            for rate, channels in attempts:
                try:
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=channels,
                        rate=rate,
                        frames_per_buffer=max(1, int(rate * self.chunk_ms / 1000)),
                        input=True,
                        input_device_index=self.device_index,
                        stream_callback=self._callback,
                        finished_callback=self._finished_callback,
                        exception_on_overflow=False,
                    )
                    stream.start_stream()
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    continue
                self._stream = stream
                self.actual_sample_rate = rate
                self.actual_channels = channels
                break
            if self._stream is None:
                self._terminate_pa(pa)
                self._pa = None
                raise CaptureError(
                    f"Não foi possível abrir o loopback '{self.device.name}': {last_exc}"
                ) from last_exc
            self._stop.clear()
            self._reader = threading.Thread(
                target=self._read_loop, args=(on_audio, on_error), name="ans-wasapi-reader", daemon=True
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
                log.exception("Erro processando áudio do loopback")
                self._error = CaptureError(f"erro processando o áudio: {exc}")
                break
        if not self._stop.is_set():
            err = self._error or CaptureError("captura loopback interrompida")
            try:
                on_error(err)
            except Exception:  # noqa: BLE001
                log.exception("Falha no callback de erro da captura")

    @staticmethod
    def _terminate_pa(pa) -> None:  # noqa: ANN001
        try:
            pa.terminate()
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        with self._lock:
            stream, reader, pa = self._stream, self._reader, self._pa
            self._stream = None
            self._reader = None
            self._pa = None
            self._stop.set()
        if stream is not None:
            for action in ("stop_stream", "close"):
                try:
                    getattr(stream, action)()
                except Exception:  # noqa: BLE001
                    pass
        if pa is not None:
            self._terminate_pa(pa)
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1.5)


class WasapiLoopbackProvider(DeviceProvider):
    """Enumera endpoints de saída do Windows como fontes de áudio do sistema."""

    name = "wasapi-loopback"

    def __init__(self, platform: str | None = None, pa_module=None) -> None:
        self._platform = platform or sys.platform
        self._pa_module = pa_module

    def _pa(self):
        if self._pa_module is None:
            self._pa_module = _import_pyaudiowpatch()
        return self._pa_module

    def available(self) -> bool:
        if self._platform != "win32":
            return False
        try:
            self._pa()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("PyAudioWPatch indisponível: %s", exc)
            return False

    def list_devices(self) -> list[DeviceInfo]:
        pyaudio = self._pa()
        pa = pyaudio.PyAudio()
        try:
            try:
                default_loopback = int(pa.get_default_wasapi_loopback().get("index", -1))
            except Exception:  # noqa: BLE001
                default_loopback = -1
            items: list[DeviceInfo] = []
            for idx in range(pa.get_device_count()):
                try:
                    info = pa.get_device_info_by_index(idx)
                except Exception:  # noqa: BLE001
                    continue
                if not _device_flag(info, "isLoopbackDevice"):
                    continue
                name = str(info.get("name", f"Saída {idx}")).strip() or f"Saída {idx}"
                channels = int(info.get("maxInputChannels") or info.get("maxOutputChannels") or 2)
                items.append(
                    DeviceInfo(
                        id=f"wasapi-loopback:{idx}",
                        name=f"Áudio do sistema — {name}",
                        kind="loopback",
                        backend="wasapi-loopback",
                        is_default=(idx == default_loopback),
                        channels=max(1, min(2, channels)),
                        sample_rate=int(info.get("defaultSampleRate") or 48000),
                        description=name,
                    )
                )
            items.sort(key=lambda d: (0 if d.is_default else 1, d.name.lower()))
            return items
        finally:
            try:
                pa.terminate()
            except Exception:  # noqa: BLE001
                pass

    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        return WasapiLoopbackCaptureStream(device, sample_rate, channels, chunk_ms, self._pa_module)
