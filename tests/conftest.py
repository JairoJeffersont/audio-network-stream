"""Fixtures e utilitários compartilhados pelos testes.

Nada aqui simula o WebRTC: os testes de ponta a ponta sobem o ``AppController``
real (Uvicorn + FastAPI + aiortc) em uma porta efêmera e conectam clientes
``aiortc`` de verdade, recebendo áudio Opus decodificado pela rede local.
Apenas a *captura* de áudio é substituída por um gerador de senoide conhecido
(440 Hz, amplitude 0,5), para que os testes possam conferir frequência e nível.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import numpy as np
import pytest
import pytest_asyncio
import websockets
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from audio_network_stream.app import AppController
from audio_network_stream.audio.base import CaptureStream, DeviceInfo, DeviceProvider

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web"

TONE_HZ = 440.0
TONE_RIGHT_HZ = 1000.0
TONE_AMP = 0.5
SOURCE_RATE = 48000
# Nível esperado de uma senoide de amplitude 0,5: rms = 0,5/sqrt(2); pico = 0,5.
EXPECTED_RMS_DB = 20 * math.log10(TONE_AMP / math.sqrt(2))  # ≈ -9,03 dBFS
EXPECTED_PEAK_DB = 20 * math.log10(TONE_AMP)  # ≈ -6,02 dBFS


# --------------------------------------------------------------------------- captura falsa
class FakeCapture(CaptureStream):
    """Gera uma senoide de frequência/amplitude conhecidas e entrega PCM s16le."""

    def __init__(
        self,
        device: DeviceInfo,
        sample_rate: int,
        channels: int,
        chunk_ms: int,
        freq: float = TONE_HZ,
        amp: float = TONE_AMP,
        fail_after: float | None = None,
        right_freq: float | None = None,
    ) -> None:
        super().__init__(device, sample_rate, channels, chunk_ms)
        self.freq = freq
        self.amp = amp
        self.right_freq = right_freq
        self.fail_after = fail_after
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._phase = 0.0
        self.started = False
        self.stopped = False

    def start(self, on_audio, on_error) -> None:
        self._stop.clear()
        self.started = True
        self._thread = threading.Thread(
            target=self._run, args=(on_audio, on_error), daemon=True, name="fake-capture"
        )
        self._thread.start()

    def _run(self, on_audio, on_error) -> None:
        try:
            frames = self.requested_sample_rate * self.chunk_ms // 1000
            next_t = time.monotonic()
            began = time.monotonic()
            while not self._stop.is_set():
                if self.fail_after is not None and time.monotonic() - began >= self.fail_after:
                    if not self._stop.is_set():
                        on_error(RuntimeError("falha simulada na captura"))
                    return
                t = np.arange(frames, dtype=np.float64) / self.requested_sample_rate + self._phase
                self._phase += frames / self.requested_sample_rate
                sig = (self.amp * 32767 * np.sin(2 * math.pi * self.freq * t)).astype("<i2")
                if self.requested_channels == 2:
                    if self.right_freq is None:
                        pcm = np.repeat(sig[:, None], 2, axis=1).tobytes()
                    else:
                        right = (
                            self.amp * 32767 * np.sin(2 * math.pi * self.right_freq * t)
                        ).astype("<i2")
                        pcm = np.stack((sig, right), axis=1).tobytes()
                elif self.requested_channels == 1:
                    pcm = sig.tobytes()
                else:
                    cols = [sig] + [np.zeros_like(sig) for _ in range(self.requested_channels - 1)]
                    pcm = np.stack(cols, axis=1).tobytes()
                on_audio(pcm)
                next_t += self.chunk_ms / 1000.0
                delay = next_t - time.monotonic()
                if delay > 0:
                    self._stop.wait(delay)
                else:
                    next_t = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                on_error(exc)

    def stop(self) -> None:
        self.stopped = True
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)


class FakeProvider(DeviceProvider):
    """Provedor com duas fontes: loopback do sistema (padrão) e microfone."""

    name = "pulse"

    def __init__(
        self,
        *,
        fail_open: bool = False,
        fail_after: float | None = None,
        right_freq: float | None = None,
    ) -> None:
        self.fail_open = fail_open
        self.fail_after = fail_after
        self.right_freq = right_freq
        self.opened: list[tuple[DeviceInfo, int, int, int]] = []
        self.captures: list[FakeCapture] = []
        self.devices = [
            DeviceInfo(
                id="pulse:fake.monitor",
                name="Áudio do sistema — Fake",
                kind="loopback",
                backend="pulse",
                is_default=True,
                description="fake.monitor",
            ),
            DeviceInfo(
                id="pulse:fake-mic",
                name="Microfone Fake",
                kind="input",
                backend="pulse",
                description="fake-mic",
            ),
        ]

    def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices)

    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        self.opened.append((device, sample_rate, channels, chunk_ms))
        if self.fail_open:
            raise RuntimeError("fonte indisponível (simulado)")
        capture = FakeCapture(
            device,
            sample_rate,
            channels,
            chunk_ms,
            fail_after=self.fail_after,
            right_freq=self.right_freq,
        )
        self.captures.append(capture)
        return capture


# --------------------------------------------------------------------------- utilidades
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_controller(tmp_path: Path, **kwargs) -> AppController:
    """Cria um ``AppController`` isolado (config e porta temporárias) com captura falsa."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    port = kwargs.pop("port", None) or free_port()
    providers = kwargs.pop("providers", None)
    if providers is None:
        providers = [FakeProvider()]
    return AppController(
        config_path=tmp_path / "config.json",
        providers=providers,
        platform="linux",
        auto_open_browser=False,
        port_override=port,
        web_assets=WEB_DIR,
        device_poll_interval=kwargs.pop("device_poll_interval", 0.4),
        stats_interval=kwargs.pop("stats_interval", 0.25),
        vu_interval=kwargs.pop("vu_interval", 0.05),
        network_poll_interval=kwargs.pop("network_poll_interval", 0.5),
        **kwargs,
    )


@contextlib.asynccontextmanager
async def running(controller: AppController) -> AsyncIterator[AppController]:
    await controller.start()
    await controller.manager.wait_ready()
    try:
        yield controller
    finally:
        with contextlib.suppress(Exception):
            await controller.shutdown()


async def wait_until(
    predicate: Callable[[], object], *, timeout: float = 8.0, interval: float = 0.05
) -> None:
    """Aguarda ``predicate()`` devolver algo verdadeiro (ou levanta TimeoutError)."""
    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        else:
            if value:
                return
        await asyncio.sleep(interval)
    raise TimeoutError(f"condição não satisfeita em {timeout}s") from last_exc


# --------------------------------------------------------------------------- cliente WebRTC
class LoopbackClient:
    """Cliente de teste: WebSocket de sinalização + ``RTCPeerConnection`` reais."""

    def __init__(
        self,
        port: int,
        *,
        name: str = "Cliente Teste",
        token: str | None = None,
        client_info: dict | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        self.port = port
        self.host = host
        self.name = name
        self.token = token
        self.client_info = client_info or {
            "name": name,
            "type": "desktop",
            "browser": "Chrome",
            "os": "Linux",
            "ua": "Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0 Safari/537.36",
        }
        self.pc: RTCPeerConnection | None = None
        self.ws = None
        self.answer: dict | None = None
        self.answer_event = asyncio.Event()
        self.messages: list[dict] = []
        self._message_event = asyncio.Event()
        self.closed = asyncio.Event()
        self.close_code: int | None = None
        self.close_reason: str = ""
        self.frames: asyncio.Queue = asyncio.Queue()
        self.track = None
        self._tasks: list[asyncio.Task] = []
        self._eof = False
        self.first_error: dict | None = None

    @property
    def ws_url(self) -> str:
        url = f"ws://{self.host}:{self.port}/ws/signal"
        if self.token is not None:
            url += f"?token={self.token}"
        return url

    async def open_ws(self) -> None:
        """Abre apenas o WebSocket (sem negociar WebRTC)."""
        self.ws = await websockets.connect(self.ws_url, max_size=1 << 20, open_timeout=5)
        self._tasks.append(asyncio.create_task(self._read_loop(), name="test-ws-reader"))

    async def connect(self, *, timeout: float = 15.0) -> None:
        await self.open_ws()
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.pc.addTransceiver("audio", direction="recvonly")

        @self.pc.on("track")
        def _on_track(track) -> None:  # noqa: ANN001
            self.track = track
            self._tasks.append(asyncio.create_task(self._drain_track(track), name="test-track-reader"))

        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)
        await self._send(
            {"type": "offer", "sdp": self.pc.localDescription.sdp, "client": self.client_info}
        )
        try:
            await asyncio.wait_for(self.answer_event.wait(), timeout=timeout)
        except TimeoutError:
            if self.first_error is not None:
                raise AssertionError(f"servidor rejeitou a conexão: {self.first_error}") from None
            raise
        if self.answer is None:
            raise AssertionError(f"conexão encerrada antes da resposta: {self.first_error or self.close_code}")
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=self.answer["sdp"], type="answer"))

    async def _send(self, payload: dict) -> None:
        assert self.ws is not None
        await self.ws.send(json.dumps(payload))

    async def send(self, payload: dict) -> None:
        await self._send(payload)

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                try:
                    message = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "answer" and self.answer is None:
                    self.answer = message
                    self.answer_event.set()
                if message.get("type") == "error" and self.first_error is None:
                    self.first_error = message
                    # uma rejeição encerra a negociação: acorda quem aguarda a resposta
                    self.answer_event.set()
                self.messages.append(message)
                self._message_event.set()
        except Exception as exc:  # noqa: BLE001 - ConnectionClosed e afins
            rcvd = getattr(exc, "rcvd", None)
            self._set_close(getattr(rcvd, "code", None), getattr(rcvd, "reason", ""))
        finally:
            self.closed.set()
            self.answer_event.set()
            self._message_event.set()

    def _set_close(self, code, reason) -> None:  # noqa: ANN001
        if self.close_code is None:
            self.close_code = self.ws.close_code if getattr(self, "ws", None) is not None else None
        if code is not None:
            self.close_code = code
        self.close_reason = reason or ""

    async def _drain_track(self, track) -> None:  # noqa: ANN001
        try:
            while True:
                frame = await track.recv()
                self.frames.put_nowait(frame)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            self._eof = True
        finally:
            self.frames.put_nowait(None)

    # ------------------------------------------------------------- observação
    async def wait_message(self, predicate: Callable[[dict], bool], *, timeout: float = 8.0) -> dict:
        """Aguarda e *remove* da fila a primeira mensagem que satisfaz ``predicate``."""
        deadline = time.monotonic() + timeout
        while True:
            for index, message in enumerate(self.messages):
                if predicate(message):
                    return self.messages.pop(index)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"mensagem esperada não chegou em {timeout}s; recebidas: "
                    f"{[m.get('type') for m in self.messages]}; erro: {self.first_error}"
                )
            self._message_event.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._message_event.wait(), timeout=remaining)

    async def wait_type(self, mtype: str, *, timeout: float = 8.0, **fields) -> dict:
        def predicate(message: dict) -> bool:
            if message.get("type") != mtype:
                return False
            return all(message.get(key) == value for key, value in fields.items())

        return await self.wait_message(predicate, timeout=timeout)

    async def wait_closed(self, *, timeout: float = 8.0) -> int | None:
        await asyncio.wait_for(self.closed.wait(), timeout=timeout)
        return self.close_code

    async def next_frame(self, *, timeout: float = 8.0):
        item = await asyncio.wait_for(self.frames.get(), timeout=timeout)
        if item is None:
            raise EOFError("a faixa de áudio terminou")
        return item

    async def collect_frames(self, count: int, *, timeout: float = 10.0) -> list:
        frames = []
        for _ in range(count):
            frames.append(await self.next_frame(timeout=timeout))
        return frames

    def drain_frames(self) -> int:
        count = 0
        while True:
            try:
                item = self.frames.get_nowait()
            except asyncio.QueueEmpty:
                return count
            if item is None:
                self.frames.put_nowait(None)
                return count
            count += 1

    async def collect_tone(self, *, min_frames: int = 20, max_seconds: float = 4.0) -> ToneResult:
        """Coleta quadros suficientes e mede o tom recebido (depois de descartar o início)."""
        start = time.monotonic()
        self.drain_frames()  # descarta o que já estava na fila
        frames = []
        while len(frames) < min_frames and time.monotonic() - start < max_seconds:
            item = await asyncio.wait_for(self.frames.get(), timeout=max_seconds)
            if item is None:
                raise EOFError("a faixa de áudio terminou antes de coletar quadros")
            frames.append(item)
        if not frames:
            raise AssertionError("nenhum quadro de áudio recebido")
        return analyze_frames(frames)

    async def close(self, *, send_bye: bool = True) -> None:
        if send_bye and self.ws is not None and not self.closed.is_set():
            with contextlib.suppress(Exception):
                await self._send({"type": "bye"})
        for task in self._tasks:
            if not task.done():
                task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        if self.ws is not None:
            with contextlib.suppress(Exception):
                await self.ws.close()
        if self.pc is not None:
            with contextlib.suppress(Exception):
                await self.pc.close()
        self.ws = None
        self.pc = None


class ToneResult:
    def __init__(self, freq_hz: float, rms_db: float, peak_db: float, frames: int, samples: int, channels: int):
        self.freq_hz = freq_hz
        self.rms_db = rms_db
        self.peak_db = peak_db
        self.frames = frames
        self.samples = samples
        self.channels = channels

    def __repr__(self) -> str:
        return (
            f"ToneResult(freq={self.freq_hz:.1f} Hz, rms={self.rms_db:.2f} dBFS, "
            f"peak={self.peak_db:.2f} dBFS, frames={self.frames}, samples={self.samples})"
        )


def analyze_frames(frames: list, channels: int = 2, *, channel: int = 0) -> ToneResult:
    """Mede frequência (cruzamentos de zero) e nível dos quadros decodificados pelo aiortc.

    ``frame.to_ndarray()`` devolve ``int16`` com forma ``(1, amostras*canais)`` — as
    amostras dos canais ficam intercaladas (LRLR...), por isso o ``reshape(-1, canais)``.
    """
    usable = frames[3:] if len(frames) > 6 else frames
    pcm = np.concatenate([frame.to_ndarray().reshape(-1, channels) for frame in usable], axis=0)
    samples = pcm[:, channel].astype(np.float64)
    centered = samples - samples.mean()
    duration = len(samples) / 48000.0
    crossings = int(np.sum(np.diff(np.signbit(centered)) != 0))
    freq = crossings / 2.0 / duration if duration > 0 else 0.0
    rms = float(np.sqrt(np.mean((samples / 32768.0) ** 2)))
    peak = float(np.max(np.abs(samples)) / 32768.0)
    return ToneResult(
        freq_hz=freq,
        rms_db=20 * math.log10(max(rms, 1e-9)),
        peak_db=20 * math.log10(max(peak, 1e-9)),
        frames=len(usable),
        samples=int(pcm.shape[0]),
        channels=channels,
    )


def analyze_stereo_frames(frames: list) -> tuple[ToneResult, ToneResult]:
    """Analisa separadamente os canais esquerdo e direito de quadros estéreo.

    Usa o pico do espectro (FFT) por canal para medir a frequência — mais robusto
    que cruzamentos de zero quando o início do fluxo traz priming/transientes.
    """
    usable = frames[5:] if len(frames) > 10 else frames
    pcm = np.concatenate([frame.to_ndarray().reshape(-1, 2) for frame in usable], axis=0)
    results: list[ToneResult] = []
    for channel in (0, 1):
        samples = pcm[:, channel].astype(np.float64)
        centered = samples - samples.mean()
        spectrum = np.abs(np.fft.rfft(centered * np.hanning(len(centered))))
        freqs = np.fft.rfftfreq(len(centered), 1 / 48000.0)
        if len(freqs) > 1:
            spectrum[0] = 0.0
        freq = float(freqs[int(np.argmax(spectrum))])
        rms = float(np.sqrt(np.mean((samples / 32768.0) ** 2)))
        peak = float(np.max(np.abs(samples)) / 32768.0)
        results.append(
            ToneResult(
                freq_hz=freq,
                rms_db=20 * math.log10(max(rms, 1e-9)),
                peak_db=20 * math.log10(max(peak, 1e-9)),
                frames=len(usable),
                samples=int(len(samples)),
                channels=2,
            )
        )
    return results[0], results[1]


# --------------------------------------------------------------------------- fixtures
@pytest_asyncio.fixture
async def app(tmp_path: Path) -> AsyncIterator[AppController]:
    """AppController real, iniciado, sem transmissão ativa."""
    controller = make_controller(tmp_path / "app")
    async with running(controller):
        yield controller


@pytest_asyncio.fixture
async def live_app(tmp_path: Path) -> AsyncIterator[AppController]:
    """AppController real com a transmissão já iniciada (senoide 440 Hz)."""
    controller = make_controller(tmp_path / "live")
    async with running(controller):
        result = await controller.manager.start_stream()
        assert result["ok"], result
        yield controller


@pytest.fixture
def port_of():
    def _port(controller: AppController) -> int:
        return controller.port

    return _port


def api_client(controller: AppController, client_host: str = "127.0.0.1"):
    """Cliente HTTP em memória (mesmo event loop) com IP de origem controlável."""
    import httpx

    transport = httpx.ASGITransport(app=controller.fastapi_app, client=(client_host, 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


@pytest.fixture
def http_factory():
    return api_client
