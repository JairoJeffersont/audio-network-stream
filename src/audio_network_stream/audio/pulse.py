"""Backend PulseAudio/PipeWire (Linux) via utilitários ``pactl`` e ``parec``.

Funciona com PulseAudio e com PipeWire (através do ``pipewire-pulse``), incluindo
captura de fontes ``*.monitor`` (áudio do sistema). Não depende de bibliotecas
nativas Python específicas do servidor de som.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Sequence

from audio_network_stream.audio.base import (
    CaptureError,
    CaptureStream,
    DeviceInfo,
    DeviceProvider,
)

log = logging.getLogger("ans.audio.pulse")

_NULL_VALUES = {"", "(null)", "None", "null"}


def _clean(value: object) -> str:
    text = str(value or "").strip()
    return "" if text in _NULL_VALUES else text


def humanize_pulse_name(name: str) -> str:
    """Transforma nomes técnicos do PulseAudio em algo legível quando não há descrição."""
    base = name
    if base.endswith(".monitor"):
        base = base[: -len(".monitor")]
    replacements = (
        ("alsa_output.", "Saída: "),
        ("alsa_input.", "Entrada: "),
        ("alsa_card.", "Placa: "),
        ("bluez_output.", "Bluetooth: "),
        ("bluez_input.", "Bluetooth: "),
        ("bluez_source.", "Bluetooth: "),
        ("alsa_output_", "Saída: "),
        ("alsa_input_", "Entrada: "),
    )
    for prefix, label in replacements:
        if base.startswith(prefix):
            rest = base[len(prefix) :].replace("_", " ").replace(".", " ")
            return (label + rest).strip()
    return base.replace("_", " ").strip()


def _pick_label(description: str, props: dict, name: str) -> str:
    for candidate in (
        description,
        props.get("device.description"),
        props.get("node.description"),
        props.get("alsa.card_name"),
        props.get("api.alsa.card.name"),
        props.get("device.product.name"),
    ):
        text = _clean(candidate)
        if text:
            return text
    return humanize_pulse_name(name)


def parse_pulse_sources(
    sources: Sequence[dict], sinks: Sequence[dict] = (), default_source: str = ""
) -> list[DeviceInfo]:
    """Constrói a lista de dispositivos a partir do JSON de ``pactl list sources/sinks``."""
    sinks_by_name = {str(s.get("name", "")): s for s in sinks if s.get("name")}
    devices: list[DeviceInfo] = []
    for source in sources:
        name = _clean(source.get("name"))
        if not name:
            continue
        props = source.get("properties") or {}
        description = _clean(source.get("description"))
        monitor_of = _clean(source.get("monitor_source"))
        if not monitor_of:
            # Alguns servidores marcam monitores apenas pelo sufixo .monitor
            if name.endswith(".monitor"):
                monitor_of = name[: -len(".monitor")]
        if monitor_of:
            sink = sinks_by_name.get(monitor_of, {})
            sink_props = sink.get("properties") or {}
            sink_label = _pick_label(
                _clean(sink.get("description")), sink_props, monitor_of
            )
            display = f"Áudio do sistema — {sink_label}"
            kind = "loopback"
        else:
            display = _pick_label(description, props, name)
            kind = "input"
        devices.append(
            DeviceInfo(
                id=f"pulse:{name}",
                name=display,
                kind=kind,
                backend="pulse",
                is_default=(name == default_source),
                channels=2,
                sample_rate=48000,
                description=name,
            )
        )

    def sort_key(dev: DeviceInfo) -> tuple:
        return (0 if dev.is_default else 1, 0 if dev.kind == "loopback" else 1, dev.name.lower())

    devices.sort(key=sort_key)
    return devices


def parse_pulse_short(
    sources_text: str, default_source: str = "", sink_names: Sequence[str] = ()
) -> list[DeviceInfo]:
    """Fallback para versões antigas do ``pactl`` sem saída JSON (``list short sources``)."""
    devices: list[DeviceInfo] = []
    for line in sources_text.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[1].strip()
        if not name:
            continue  # linha vazia ou formato inesperado
        if name.endswith(".monitor"):
            base = name[: -len(".monitor")]
            label = humanize_pulse_name(base).replace("Saída: ", "")
            display = f"Áudio do sistema — {label}"
            kind = "loopback"
        else:
            display = humanize_pulse_name(name)
            kind = "input"
        devices.append(
            DeviceInfo(
                id=f"pulse:{name}",
                name=display,
                kind=kind,
                backend="pulse",
                is_default=(name == default_source),
                description=name,
            )
        )
    devices.sort(key=lambda d: (0 if d.is_default else 1, 0 if d.kind == "loopback" else 1, d.name.lower()))
    return devices


class PulseCaptureStream(CaptureStream):
    """Captura de uma fonte PulseAudio/PipeWire usando ``parec``."""

    def __init__(self, device: DeviceInfo, sample_rate: int, channels: int, chunk_ms: int = 10) -> None:
        super().__init__(device, sample_rate, channels, chunk_ms)
        if not device.id.startswith("pulse:"):
            raise ValueError("dispositivo não pertence ao backend Pulse")
        self.source_name = device.id.split(":", 1)[1]
        self._proc: subprocess.Popen[bytes] | None = None
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=8)
        self._lock = threading.Lock()

    def _stderr_reader(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stderr is not None
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_tail.append(line)
        except Exception:  # noqa: BLE001
            pass

    def start(self, on_audio, on_error) -> None:
        with self._lock:
            if self._proc is not None:
                raise CaptureError("captura já iniciada")
            parec = shutil.which("parec")
            if not parec:
                raise CaptureError("'parec' não encontrado (instale pulseaudio-utils)")
            chunk_bytes = (
                self.requested_sample_rate * self.chunk_ms // 1000 * self.requested_channels * 2
            )
            cmd = [
                parec,
                f"--device={self.source_name}",
                "--format=s16le",
                f"--rate={self.requested_sample_rate}",
                f"--channels={self.requested_channels}",
                "--raw",
                "--latency-msec=20",
                "--client-name=Audio Network Stream",
            ]
            self._stop.clear()
            self._stderr_tail.clear()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise CaptureError(f"não foi possível executar parec: {exc}") from exc
            self._proc = proc
            self._stderr_thread = threading.Thread(
                target=self._stderr_reader, args=(proc,), name="ans-parec-stderr", daemon=True
            )
            self._stderr_thread.start()
            self._reader = threading.Thread(
                target=self._read_loop,
                args=(proc, chunk_bytes, on_audio, on_error),
                name="ans-parec-reader",
                daemon=True,
            )
            self._reader.start()

    def _read_loop(self, proc: subprocess.Popen[bytes], chunk_bytes: int, on_audio, on_error) -> None:
        stdout = proc.stdout
        assert stdout is not None
        try:
            while not self._stop.is_set():
                data = stdout.read(chunk_bytes)
                if not data:
                    break
                on_audio(data)
        except Exception as exc:  # noqa: BLE001
            if not self._stop.is_set():
                log.exception("Erro lendo áudio do parec")
                self._emit_error(on_error, f"erro de leitura do áudio: {exc}")
            return
        if not self._stop.is_set():
            code = proc.poll()
            if code is None:
                try:
                    code = proc.wait(timeout=0.5)
                except Exception:  # noqa: BLE001
                    code = None
            tail = "; ".join(self._stderr_tail) if self._stderr_tail else ""
            self._emit_error(
                on_error,
                f"a captura foi encerrada inesperadamente (código {code})" + (f": {tail}" if tail else ""),
            )

    def _emit_error(self, on_error, message: str) -> None:
        err = CaptureError(f"Fonte '{self.device.name}': {message}")
        log.warning("%s", err)
        try:
            on_error(err)
        except Exception:  # noqa: BLE001
            log.exception("Falha no callback de erro da captura")

    def stop(self) -> None:
        with self._lock:
            proc, reader, stderr_thread = self._proc, self._reader, self._stderr_thread
            self._proc = None
            self._reader = None
            self._stderr_thread = None
            self._stop.set()
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                log.debug("Falha ao encerrar parec", exc_info=True)
            for pipe in (proc.stdout, proc.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass
        for thread in (reader, stderr_thread):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=1.5)


class PulseProvider(DeviceProvider):
    """Provedor de dispositivos baseado em PulseAudio/PipeWire."""

    name = "pulse"

    def __init__(self, platform: str | None = None) -> None:
        self._platform = platform or sys.platform
        self._available: bool | None = None

    def _run(self, args: list[str], timeout: float = 4.0) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    @staticmethod
    def _decode(data: bytes) -> str:
        return data.decode("utf-8", errors="replace")

    def available(self) -> bool:
        if not self._platform.startswith("linux"):
            return False
        if self._available is None:
            ok = bool(shutil.which("pactl") and shutil.which("parec"))
            if ok:
                try:
                    proc = self._run(["pactl", "info"], timeout=3.0)
                    ok = proc.returncode == 0
                except Exception:  # noqa: BLE001
                    ok = False
            self._available = ok
        return self._available

    def _pactl_json(self, what: str) -> list[dict]:
        proc = self._run(["pactl", "-f", "json", "list", what])
        if proc.returncode != 0:
            raise RuntimeError(
                f"pactl list {what} falhou: {self._decode(proc.stderr).strip()[:200]}"
            )
        data = json.loads(self._decode(proc.stdout) or "[]")
        if not isinstance(data, list):
            raise RuntimeError("resposta JSON inesperada do pactl")
        return data

    def _default_source(self) -> str:
        try:
            proc = self._run(["pactl", "get-default-source"], timeout=2.0)
            if proc.returncode == 0:
                return self._decode(proc.stdout).strip().splitlines()[0].strip()
        except Exception:  # noqa: BLE001
            pass
        return ""

    def list_devices(self) -> list[DeviceInfo]:
        default_source = self._default_source()
        try:
            sources = self._pactl_json("sources")
        except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
            log.debug("JSON do pactl indisponível (%s); usando fallback texto", exc)
            proc = self._run(["pactl", "list", "short", "sources"])
            if proc.returncode != 0:
                raise RuntimeError("não foi possível listar as fontes de áudio do PulseAudio") from exc
            sinks_proc = self._run(["pactl", "list", "short", "sinks"])
            sink_names = []
            if sinks_proc.returncode == 0:
                for line in self._decode(sinks_proc.stdout).splitlines():
                    parts = line.split()
                    if len(parts) >= 2:
                        sink_names.append(parts[1])
            return parse_pulse_short(self._decode(proc.stdout), default_source, sink_names)
        try:
            sinks = self._pactl_json("sinks")
        except Exception:  # noqa: BLE001
            sinks = []
        return parse_pulse_sources(sources, sinks, default_source)

    def open_capture(
        self, device: DeviceInfo, sample_rate: int = 48000, channels: int = 2, chunk_ms: int = 10
    ) -> CaptureStream:
        return PulseCaptureStream(device, sample_rate, channels, chunk_ms)


def pulse_env_for_tests() -> dict[str, str]:
    """Utilidade para depuração manual."""
    return {**os.environ, "LC_ALL": "C"}
