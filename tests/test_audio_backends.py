"""Backends de captura (PulseAudio, PortAudio, WASAPI loopback), dispositivos e rede."""

from __future__ import annotations

import json
import socket
import subprocess
import types

import pytest

from audio_network_stream.audio.base import CaptureError, DeviceInfo, device_signature
from audio_network_stream.audio.devices import DeviceManager, DeviceWatcher, default_providers
from audio_network_stream.audio.portaudio import SoundDeviceProvider
from audio_network_stream.audio.pulse import (
    PulseCaptureStream,
    PulseProvider,
    humanize_pulse_name,
    parse_pulse_short,
    parse_pulse_sources,
)
from audio_network_stream.audio.windows_loopback import WasapiLoopbackProvider, _device_flag
from audio_network_stream.network.interfaces import (
    InterfaceInfo,
    NetworkWatcher,
    build_snapshot,
    classify_interface,
    default_route_interface,
    is_private_ipv4,
    list_interfaces,
    score_interface,
)


# --------------------------------------------------------------------------- PulseAudio
def test_parse_pulse_sources_identifies_monitors_and_inputs():
    sources = [
        {
            "name": "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
            "description": "Monitor of Built-in Audio Analog Stereo",
            "monitor_source": "alsa_output.pci-0000_00_1f.3.analog-stereo",
            "properties": {"device.description": "Built-in Audio Analog Stereo"},
        },
        {
            "name": "alsa_input.pci-0000_00_1f.3.analog-stereo",
            "description": "Built-in Audio Analog Stereo",
            "monitor_source": "(null)",
            "properties": {"device.description": "Built-in Audio Analog Stereo"},
        },
        {
            "name": "alsa_output.usb-headset.monitor",
            "description": "",  # sem descrição: usa o nome do sink
            "properties": {},
        },
        {
            "name": "weird_source",
            "description": "(null)",
            "properties": {},
        },
    ]
    sinks = [
        {
            "name": "alsa_output.pci-0000_00_1f.3.analog-stereo",
            "description": "Built-in Audio Analog Stereo",
            "properties": {},
        },
        {"name": "alsa_output.usb-headset", "description": "Fone USB", "properties": {}},
    ]
    devices = parse_pulse_sources(sources, sinks, default_source="alsa_input.pci-0000_00_1f.3.analog-stereo")
    by_id = {d.id: d for d in devices}
    assert set(by_id) == {
        "pulse:alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
        "pulse:alsa_input.pci-0000_00_1f.3.analog-stereo",
        "pulse:alsa_output.usb-headset.monitor",
        "pulse:weird_source",
    }
    built_in = by_id["pulse:alsa_output.pci-0000_00_1f.3.analog-stereo.monitor"]
    assert built_in.kind == "loopback"
    assert built_in.backend == "pulse"
    assert built_in.name == "Áudio do sistema — Built-in Audio Analog Stereo"
    assert built_in.description == "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor"

    usb = by_id["pulse:alsa_output.usb-headset.monitor"]
    assert usb.kind == "loopback"
    assert usb.name == "Áudio do sistema — Fone USB"  # sem monitor_source: sufixo .monitor identifica

    mic = by_id["pulse:alsa_input.pci-0000_00_1f.3.analog-stereo"]
    assert mic.kind == "input"
    assert mic.name == "Built-in Audio Analog Stereo"
    assert mic.is_default is True

    weird = by_id["pulse:weird_source"]
    assert weird.kind == "input"
    assert weird.name == "weird source"  # humanizado a partir do nome técnico

    # ordenação: padrão primeiro, depois loopbacks, depois entradas (por nome)
    assert devices[0].id == "pulse:alsa_input.pci-0000_00_1f.3.analog-stereo"
    assert [d.kind for d in devices[1:3]] == ["loopback", "loopback"]
    assert devices[-1].id == "pulse:weird_source"


def test_parse_pulse_sources_skips_entries_without_name_and_handles_nulls():
    devices = parse_pulse_sources(
        [
            {"name": "", "description": "sem nome"},
            {"name": "ok", "description": "None", "properties": {"node.description": "Do nó"}},
            {"name": "vazio", "properties": {"alsa.card_name": "Placa X"}},
        ]
    )
    assert [d.id for d in devices] == ["pulse:ok", "pulse:vazio"]
    assert devices[0].name == "Do nó"
    assert devices[1].name == "Placa X"


def test_parse_pulse_short_fallback():
    text = (
        "0\talsa_output.pci.analog-stereo.monitor\tmodule-alsa-card.c\ts16le 2ch 48000Hz\tSUSPENDED\n"
        "1\talsa_input.pci.analog-stereo\tmodule-alsa-card.c\ts16le 2ch 48000Hz\tRUNNING\n"
        "linha-sem-tabs\n"
        "2\talsa_output.usb_audio\tmodule.c\ts16le 2ch 44100Hz\tIDLE\n"
    )
    devices = parse_pulse_short(text, default_source="alsa_input.pci.analog-stereo")
    assert [d.id for d in devices] == [
        "pulse:alsa_input.pci.analog-stereo",
        "pulse:alsa_output.pci.analog-stereo.monitor",
        "pulse:alsa_output.usb_audio",
    ]
    monitor = devices[1]
    assert monitor.kind == "loopback"
    assert monitor.name == "Áudio do sistema — pci analog-stereo"
    assert devices[2].kind == "input"
    assert devices[0].is_default is True


def test_humanize_pulse_name():
    assert humanize_pulse_name("alsa_output.pci_analog-stereo") == "Saída: pci analog-stereo"
    assert humanize_pulse_name("alsa_input.usb_mic") == "Entrada: usb mic"
    assert humanize_pulse_name("bluez_output.AA_BB.monitor") == "Bluetooth: AA BB"
    assert humanize_pulse_name("alsa_card.pci") == "Placa: pci"
    assert humanize_pulse_name("meu_dispositivo") == "meu dispositivo"


class _FakePulseProvider(PulseProvider):
    def __init__(self, responses):
        super().__init__(platform="linux")
        self.responses = responses
        self.calls = []

    def _run(self, args, timeout=4.0):
        self.calls.append(args)
        key = " ".join(args)
        item = self.responses.get(key, (1, "", "não configurado"))
        if isinstance(item, Exception):
            raise item
        code, out, err = item
        return subprocess.CompletedProcess(args, code, out.encode(), err.encode())


def test_pulse_provider_json_path():
    sources = [
        {"name": "mic1", "description": "Microfone", "properties": {}},
        {"name": "out1.monitor", "description": "Monitor", "monitor_source": "out1", "properties": {}},
    ]
    sinks = [{"name": "out1", "description": "Alto-falantes", "properties": {}}]
    provider = _FakePulseProvider(
        {
            "pactl get-default-source": (0, "mic1\n", ""),
            "pactl -f json list sources": (0, json.dumps(sources), ""),
            "pactl -f json list sinks": (0, json.dumps(sinks), ""),
        }
    )
    devices = provider.list_devices()
    assert [d.id for d in devices] == ["pulse:mic1", "pulse:out1.monitor"]
    assert devices[0].is_default is True
    assert devices[1].name == "Áudio do sistema — Alto-falantes"


def test_pulse_provider_falls_back_to_text_when_json_unavailable():
    provider = _FakePulseProvider(
        {
            "pactl -f json list sources": (1, "", "opção -f desconhecida"),
            "pactl list short sources": (
                0,
                "0\tout1.monitor\tmodule\ts16le\n1\tmic1\tmodule\ts16le\n",
                "",
            ),
            "pactl list short sinks": (0, "0\tout1\tmodule\ts16le\n", ""),
            "pactl get-default-source": (0, "mic1\n", ""),
        }
    )
    devices = provider.list_devices()
    assert [d.id for d in devices] == ["pulse:mic1", "pulse:out1.monitor"]
    assert devices[1].kind == "loopback"


def test_pulse_provider_raises_when_everything_fails():
    provider = _FakePulseProvider(
        {
            "pactl -f json list sources": (1, "", "sem servidor"),
            "pactl list short sources": (1, "", "sem servidor"),
        }
    )
    with pytest.raises(RuntimeError, match="não foi possível listar"):
        provider.list_devices()


def test_pulse_provider_missing_sinks_is_not_fatal():
    sources = [{"name": "mic1", "description": "Microfone", "properties": {}}]
    provider = _FakePulseProvider(
        {
            "pactl -f json list sources": (0, json.dumps(sources), ""),
            "pactl -f json list sinks": (1, "", "falhou"),
        }
    )
    assert [d.id for d in provider.list_devices()] == ["pulse:mic1"]


def test_pulse_provider_available_uses_pactl_info(monkeypatch):
    provider = PulseProvider(platform="linux")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in {"pactl", "parec"} else None)
    provider._run = lambda args, timeout=4.0: subprocess.CompletedProcess(args, 0, b"Server Name: PulseAudio", b"")  # type: ignore[method-assign]
    assert provider.available() is True
    assert PulseProvider(platform="win32").available() is False

    provider2 = PulseProvider(platform="linux")
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert provider2.available() is False


def test_pulse_provider_open_capture_rejects_foreign_device():
    provider = PulseProvider(platform="linux")
    foreign = DeviceInfo(id="portaudio:3", name="X", kind="input", backend="portaudio")
    with pytest.raises(ValueError):
        provider.open_capture(foreign)
    device = DeviceInfo(id="pulse:mic1", name="Mic", kind="input", backend="pulse")
    stream = provider.open_capture(device)
    assert isinstance(stream, PulseCaptureStream)
    assert stream.source_name == "mic1"


def test_pulse_capture_start_fails_cleanly_without_parec(monkeypatch):
    device = DeviceInfo(id="pulse:mic1", name="Mic", kind="input", backend="pulse")
    stream = PulseCaptureStream(device, 48000, 2, 10)
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(CaptureError, match="parec"):
        stream.start(lambda pcm: None, lambda err: None)
    stream.stop()  # idempotente mesmo sem ter iniciado


def test_pulse_capture_with_fake_parec_process(monkeypatch):
    import time

    device = DeviceInfo(id="pulse:mic1", name="Mic", kind="input", backend="pulse")
    stream = PulseCaptureStream(device, 48000, 2, 10)
    chunk = stream.requested_sample_rate * stream.chunk_ms // 1000 * 2 * 2  # 3840 bytes
    payload = b"\x01\x00\x02\x00" * (chunk // 4)
    import threading

    class FakeStdout:
        """Simula o cano do parec: bloqueia até haver dados ou EOF."""

        def __init__(self):
            self.cond = threading.Condition()
            self.data = bytearray(payload * 3)
            self.eof = False
            self.closed = False

        def read(self, n):
            with self.cond:
                while not self.data and not self.eof:
                    self.cond.wait(timeout=0.1)
                if not self.data:
                    return b""  # EOF
                out = bytes(self.data[:n])
                del self.data[:n]
                return out

        def finish(self):
            with self.cond:
                self.eof = True
                self.cond.notify_all()

        def close(self):
            self.closed = True

    class FakeStderr:
        def __init__(self):
            self.lines = [b""]
            self.closed = False

        def readline(self):
            return self.lines.pop(0) if self.lines else b""

        def close(self):
            self.closed = True

    class FakeProc:
        def __init__(self):
            self.stdout = FakeStdout()
            self.stderr = FakeStderr()
            self.returncode = None
            self.terminated = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = -15
            self.stdout.finish()

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    proc = FakeProc()
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/parec")
    popen_calls = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append(cmd)
        return proc

    monkeypatch.setattr("subprocess.Popen", fake_popen)

    received: list[bytes] = []
    got_three = threading.Event()

    def on_audio(data):
        received.append(data)
        if len(received) >= 3:
            got_three.set()

    errors: list[Exception] = []
    stream.start(on_audio, errors.append)
    assert got_three.wait(3.0)
    cmd = popen_calls[0]
    assert cmd[0] == "/usr/bin/parec"
    assert "--device=mic1" in cmd
    assert "--format=s16le" in cmd and "--rate=48000" in cmd and "--channels=2" in cmd
    # fluxo encerrando naturalmente (EOF): erro reportado uma vez
    proc.stdout.finish()
    deadline = time.time() + 3
    while not errors and time.time() < deadline:
        time.sleep(0.02)
    assert errors and isinstance(errors[0], CaptureError)
    assert "encerrada inesperadamente" in str(errors[0])
    stream.stop()
    assert proc.terminated is True
    assert all(isinstance(c, bytes) and len(c) == chunk for c in received[:3])


# --------------------------------------------------------------------------- PortAudio
class _FakeSoundDevice:
    def __init__(self, hostapis=None, default=(0, 1)):
        self._devices = [
            {"name": "Alto-falantes", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "hostapi": 0},
            {"name": "Microfone USB", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0, "hostapi": 0},
            {"name": "Line In", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 44100.0, "hostapi": 1},
            {"name": "Microfone USB", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 44100.0, "hostapi": 1},
        ]
        self.default = types.SimpleNamespace(device=default)
        self.hostapis = hostapis or [
            {"name": "ALSA", "default_input_device": 1, "default_output_device": 0},
            {"name": "JACK", "default_input_device": 3, "default_output_device": -1},
        ]

    def query_devices(self):
        return self._devices

    def query_hostapis(self):
        return self.hostapis


def test_sounddevice_provider_lists_only_preferred_hostapi_input_devices():
    provider = SoundDeviceProvider(platform="linux", sd_module=_FakeSoundDevice(default=(1, 0)))
    devices = provider.list_devices()
    # no Linux o PortAudio prioriza o hostapi ALSA (índice 0); JACK (índice 1) fica de fora
    assert [d.id for d in devices] == ["portaudio:1"]
    assert all(d.kind == "input" and d.backend == "portaudio" for d in devices)
    mic = devices[0]
    assert mic.name == "Microfone USB"
    assert mic.description == "ALSA"
    assert mic.is_default is True
    assert mic.channels == 2
    assert mic.sample_rate == 48000


def test_sounddevice_provider_uses_all_hostapis_when_preferred_has_no_inputs():
    sd = _FakeSoundDevice(
        hostapis=[{"name": "WASAPI", "default_input_device": -1, "default_output_device": 1}, {"name": "MME"}],
        default=(2, 0),
    )
    # nenhum hostapi preferido no Linux (sem ALSA na lista): usa todos os hostapis
    provider = SoundDeviceProvider(platform="linux", sd_module=sd)
    devices = provider.list_devices()
    assert [d.id for d in devices] == ["portaudio:2", "portaudio:1", "portaudio:3"]
    # ordem: padrão primeiro (índice 2, Line In), depois por nome
    assert devices[0].name == "Line In" and devices[0].is_default is True
    assert devices[0].description == "MME"
    assert devices[1].id == "portaudio:1" and devices[1].description == "WASAPI"
    assert devices[2].id == "portaudio:3" and devices[2].description == "MME"
    # Windows prioriza WASAPI (índice 0): apenas dispositivos desse hostapi
    win = SoundDeviceProvider(platform="win32", sd_module=sd)
    devices_win = win.list_devices()
    assert [d.id for d in devices_win] == ["portaudio:1"]
    assert devices_win[0].name == "Microfone USB" and devices_win[0].is_default is False


def test_sounddevice_provider_handles_backend_failure():
    class Broken:
        def query_devices(self):
            raise RuntimeError("sem PortAudio")

    provider = SoundDeviceProvider(platform="linux", sd_module=Broken())
    with pytest.raises(RuntimeError, match="sem PortAudio"):
        provider.list_devices()


def test_sounddevice_provider_falls_back_when_sounddevice_missing(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sounddevice":
            raise ImportError("no sounddevice")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    provider = SoundDeviceProvider(platform="linux")
    with pytest.raises(RuntimeError, match="sounddevice"):
        provider.list_devices()


def test_sounddevice_provider_real_machine_lists_devices_or_reports_clearly():
    provider = SoundDeviceProvider(platform="linux")
    try:
        devices = provider.list_devices()
    except Exception as exc:  # pragma: no cover - depende do ambiente
        assert "sounddevice" in str(exc).lower() or "portaudio" in str(exc).lower()
        return
    for device in devices:
        assert device.id.startswith("portaudio:")
        assert device.kind == "input"


# --------------------------------------------------------------------------- WASAPI loopback (Windows)
def _fake_pyaudio():
    class FakeStream:
        def __init__(self, callback):
            self.callback = callback
            self.stopped = False
            self.closed = False

        def start_stream(self):
            pass

        def stop_stream(self):
            self.stopped = True

        def is_active(self):
            return not self.stopped

        def close(self):
            self.closed = True

    class FakePA:
        paInt16 = 8
        paContinue = 0
        paComplete = 1

        def __init__(self):
            self.terminated = False
            self.opened = []
            self.streams = []
            self._devices = [
                {"index": 0, "name": "Microfone", "maxInputChannels": 2, "maxOutputChannels": 0, "defaultSampleRate": 48000.0},
                {
                    "index": 1,
                    "name": "Alto-falantes",
                    "maxInputChannels": 0,
                    "maxOutputChannels": 2,
                    "defaultSampleRate": 48000.0,
                    "isLoopbackDevice": True,
                },
                {
                    "index": 2,
                    "name": "HDMI",
                    "maxInputChannels": 0,
                    "maxOutputChannels": 2,
                    "defaultSampleRate": 44100.0,
                    "isLoopbackDevice": "true",
                },
            ]

        def get_default_wasapi_loopback(self):
            return {"index": 1}

        def get_device_count(self):
            return len(self._devices)

        def get_device_info_by_index(self, index):
            if index == 99:
                raise RuntimeError("dispositivo sumiu")
            return self._devices[index]

        def open(self, **kwargs):
            self.opened.append(kwargs)
            stream = FakeStream(kwargs["stream_callback"])
            self.streams.append(stream)
            return stream

        def terminate(self):
            self.terminated = True

    return types.SimpleNamespace(
        PyAudio=FakePA,
        paInt16=8,
        paContinue=0,
        paComplete=1,
        paWASAPI=1,
        paInput=1,
    )


def test_wasapi_loopback_provider_lists_devices_with_fake_pyaudio():
    provider = WasapiLoopbackProvider(platform="win32", pa_module=_fake_pyaudio())
    devices = provider.list_devices()
    assert [d.id for d in devices] == ["wasapi-loopback:1", "wasapi-loopback:2"]
    device = devices[0]
    assert device.kind == "loopback"
    assert device.backend == "wasapi-loopback"
    assert device.name == "Áudio do sistema — Alto-falantes"
    assert device.is_default is True
    assert device.sample_rate == 48000
    assert devices[1].name == "Áudio do sistema — HDMI"
    assert devices[1].is_default is False
    assert devices[1].sample_rate == 44100
    assert provider.available() is True


def test_wasapi_loopback_provider_unavailable_without_module():
    provider = WasapiLoopbackProvider(platform="win32")
    if provider.available():  # pragma: no cover - só ocorre se PyAudioWPatch estiver instalado
        pytest.skip("PyAudioWPatch instalado neste ambiente")
    with pytest.raises(ModuleNotFoundError):
        provider.list_devices()
    assert WasapiLoopbackProvider(platform="linux", pa_module=_fake_pyaudio()).available() is False


def test_wasapi_loopback_invalid_id_and_device_flag():
    assert _device_flag({"isLoopbackDevice": "true"}, "isLoopbackDevice") is True
    assert _device_flag({"isLoopbackDevice": "0"}, "isLoopbackDevice") is False
    assert _device_flag({}, "isLoopbackDevice") is False
    with pytest.raises(ValueError):
        WasapiLoopbackProvider(platform="win32", pa_module=_fake_pyaudio()).open_capture(
            DeviceInfo(id="portaudio:1", name="X", kind="input", backend="portaudio")
        )


# --------------------------------------------------------------------------- DeviceManager
class _Provider:
    def __init__(self, name, devices=None, error=None):
        self.name = name
        self._devices = devices or []
        self.error = error
        self.opened = []

    def list_devices(self):
        if self.error:
            raise RuntimeError(self.error)
        return list(self._devices)

    def open_capture(self, device, sample_rate=48000, channels=2, chunk_ms=10):
        self.opened.append((device, sample_rate, channels, chunk_ms))
        return ("capture", device.id)


def _dev(id_, kind, backend, default=False, name=None):
    return DeviceInfo(id=id_, name=name or id_, kind=kind, backend=backend, is_default=default)


def test_device_manager_aggregates_deduplicates_and_reports_errors():
    pulse = _Provider("pulse", [_dev("pulse:a", "loopback", "pulse", default=True), _dev("pulse:mic", "input", "pulse")])
    pa = _Provider("portaudio", [_dev("pulse:a", "loopback", "pulse"), _dev("portaudio:1", "input", "portaudio")])
    broken = _Provider("broken", error="backend fora do ar")
    manager = DeviceManager(providers=[pulse, pa, broken])
    changed, devices = manager.refresh()
    assert changed is True  # primeira enumeração sempre conta como mudança
    assert [d.id for d in devices] == ["pulse:a", "pulse:mic", "portaudio:1"]
    assert manager.errors == {"broken": "backend fora do ar"}
    assert manager.refresh()[0] is False  # sem mudanças
    # default_device prefere entrada padrão; depois qualquer padrão; depois entrada; depois loopback
    assert manager.default_device().id == "pulse:a"  # único is_default (loopback)
    pulse._devices[1] = _dev("pulse:mic", "input", "pulse", default=True)
    manager.refresh()
    assert manager.default_device().id == "pulse:mic"


def test_device_manager_resolve_and_open_capture():
    pulse = _Provider("pulse", [_dev("pulse:a", "loopback", "pulse")])
    pa = _Provider("portaudio", [_dev("portaudio:1", "input", "portaudio", default=True)])
    manager = DeviceManager(providers=[pulse, pa])
    # resolve dispara refresh automático se ainda não enumerou
    assert manager.resolve("").id == "portaudio:1"
    assert manager.resolve("pulse:a").id == "pulse:a"
    assert manager.resolve("inexistente").id == "portaudio:1"  # cai para a padrão
    manager.refresh()
    result = manager.open_capture(manager.get("portaudio:1"), 44100, 1, 20)
    assert result == ("capture", "portaudio:1")
    assert pa.opened == [(manager.get("portaudio:1"), 44100, 1, 20)]
    assert manager.provider_for(manager.get("pulse:a")) is pulse


def test_device_manager_provider_for_unknown_backend():
    manager = DeviceManager(providers=[_Provider("pulse", []), _Provider("portaudio", [])])
    with pytest.raises(LookupError):
        manager.provider_for(_dev("wasapi-loopback:1", "loopback", "wasapi-loopback"))


def test_device_manager_with_empty_providers_and_no_devices():
    manager = DeviceManager(providers=[])
    changed, devices = manager.refresh()
    assert changed is True and devices == []
    assert manager.default_device() is None
    assert manager.resolve("qualquer") is None


def test_device_watcher_notifies_only_on_change():
    pulse = _Provider("pulse", [_dev("pulse:a", "loopback", "pulse")])
    manager = DeviceManager(providers=[pulse])
    events = []
    watcher = DeviceWatcher(manager, events.append, interval=60)
    assert watcher.poll_once() is True
    assert len(events) == 1
    assert watcher.poll_once() is False  # nada mudou
    assert len(events) == 1
    pulse._devices.append(_dev("pulse:b", "input", "pulse"))
    assert watcher.poll_once() is True
    assert len(events) == 2
    assert [d.id for d in events[-1]] == ["pulse:a", "pulse:b"]


def test_device_signature_detects_changes():
    a = _dev("x", "input", "pulse", name="A")
    b = _dev("x", "input", "pulse", name="A")
    c = _dev("x", "input", "pulse", name="B")
    assert device_signature([a]) == device_signature([b])
    assert device_signature([a]) != device_signature([c])


def test_default_providers_for_platforms(monkeypatch):
    class FakePulse:
        def __init__(self, platform=None):
            self.platform = platform

        def available(self):
            return True

    class FakeSD:
        def __init__(self, platform=None):
            self.platform = platform

    monkeypatch.setattr("audio_network_stream.audio.pulse.PulseProvider", FakePulse)
    monkeypatch.setattr("audio_network_stream.audio.portaudio.SoundDeviceProvider", FakeSD)
    providers = default_providers("linux")
    assert [type(p).__name__ for p in providers] == ["FakePulse"]

    monkeypatch.setattr(FakePulse, "available", lambda self: False)
    providers = default_providers("linux")
    assert [type(p).__name__ for p in providers] == ["FakeSD"]

    providers = default_providers("windows")
    assert [type(p).__name__ for p in providers] == ["FakeSD"]


# --------------------------------------------------------------------------- rede
@pytest.mark.parametrize(
    ("name", "desc", "expected"),
    [
        ("eth0", "", "ethernet"),
        ("enp3s0", "", "ethernet"),
        ("wlp2s0", "", "wifi"),
        ("wlan0", "", "wifi"),
        ("br-1234", "", "virtual"),
        ("docker0", "", "virtual"),
        ("tailscale0", "", "virtual"),
        ("wg0", "", "virtual"),
        ("lo", "", "other"),  # filtrado antes por list_interfaces (loopback)
        ("Ethernet", "Intel(R) Ethernet Connection", "ethernet"),
        ("Wi-Fi", "Wireless Network Adapter", "wifi"),
        ("Conexão de Rede 2", "VMware Virtual Ethernet Adapter", "virtual"),
        ("X", "", "other"),
    ],
)
def test_classify_interface(name, desc, expected):
    assert classify_interface(name, desc) == expected


def test_score_interface_prefers_ethernet_rfc1918_default_route():
    eth = score_interface("enp3s0", "192.168.1.20", default_route=True, speed_mbps=1000)
    wifi = score_interface("wlp2s0", "192.168.1.30", default_route=False, speed_mbps=300)
    docker = score_interface("docker0", "172.17.0.1", default_route=False)
    down = score_interface("eth1", "192.168.1.50", is_up=False)
    assert eth > wifi > docker
    assert down == -1000
    cgnat = score_interface("eth9", "100.64.1.2")
    public = score_interface("eth9", "8.8.8.8")
    assert cgnat > public
    assert score_interface("weird0", "10.0.0.5") > score_interface("weird0", "8.8.8.8")


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("192.168.0.10", True),
        ("10.1.2.3", True),
        ("172.20.0.1", True),
        ("127.0.0.1", False),
        ("169.254.1.1", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),
        ("8.8.8.8", False),
        ("não-é-ip", False),
    ],
)
def test_is_private_ipv4(ip, expected):
    assert is_private_ipv4(ip) is expected


def _fake_psutil(interfaces):
    """interfaces: dict nome -> (ip, isup, speed, family)."""
    class _Addr:
        def __init__(self, ip, family):
            self.address = ip
            self.netmask = "255.255.255.0"
            self.family = family

    class _Stat:
        def __init__(self, isup, speed):
            self.isup = isup
            self.speed = speed

    class _Ps:
        def net_if_addrs(self):
            return {
                name: [_Addr(ip, socket.AF_INET), _Addr("fe80::1", socket.AF_INET6)]
                for name, (ip, _up, _speed, _fam) in interfaces.items()
            }

        def net_if_stats(self):
            return {name: _Stat(up, speed) for name, (_ip, up, speed, _fam) in interfaces.items()}

    return _Ps()


def test_list_interfaces_filters_and_sorts():
    fake = _fake_psutil(
        {
            "lo": ("127.0.0.1", True, 0, None),
            "docker0": ("172.17.0.1", True, 0, None),
            "wlan0": ("192.168.1.30", True, 300, None),
            "eth0": ("192.168.1.20", True, 1000, None),
            "eth1": ("10.0.0.9", False, 1000, None),
            "eth2": ("169.254.5.5", True, 1000, None),
        }
    )
    items = list_interfaces(psutil_module=fake, default_route="eth0")
    assert [i.name for i in items] == ["eth0", "wlan0", "docker0", "eth1"]
    assert items[0].is_recommended is True
    assert items[0].is_private is True
    assert items[1].kind == "wifi"
    assert items[2].kind == "virtual"
    assert sum(i.is_recommended for i in items) == 1
    assert items[0].to_dict()["name"] == "eth0"


def test_list_interfaces_tolerates_psutil_errors():
    class Broken:
        def net_if_addrs(self):
            raise OSError("sem permissão")

    assert list_interfaces(psutil_module=Broken(), default_route="") == []


def test_default_route_interface_parses_proc_route(tmp_path):
    content = (
        "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
        "eth0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
        "wlan0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
        "docker0\t0011A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
    )
    path = tmp_path / "route"
    path.write_text(content, encoding="ascii")
    assert default_route_interface(path) == "wlan0"  # menor métrica
    assert default_route_interface(tmp_path / "inexistente") == ""


def test_build_snapshot_auto_and_manual_selection():
    interfaces = [
        InterfaceInfo(name="wlan0", ip="192.168.0.50", kind="wifi", is_private=True, score=80, is_recommended=True),
        InterfaceInfo(name="docker0", ip="172.17.0.1", kind="virtual", is_private=True, score=40),
    ]
    auto = build_snapshot(interfaces, "", 8765)
    assert auto.selected.name == "wlan0"
    assert auto.url == "http://192.168.0.50:8765"
    assert auto.manual is False
    assert auto.to_dict()["selected"]["name"] == "wlan0"

    manual = build_snapshot(interfaces, "docker0", 8765)
    assert manual.selected.name == "docker0"
    assert manual.manual is True and manual.selected.is_manual is True
    assert manual.url == "http://172.17.0.1:8765"

    # preferência por interface inexistente ou inativa: volta à recomendada
    missing = build_snapshot(interfaces, "eth9", 8765)
    assert missing.selected.name == "wlan0" and missing.manual is False
    down = [InterfaceInfo(name="eth1", ip="10.0.0.2", is_up=False, is_recommended=True), interfaces[0]]
    assert build_snapshot(down, "eth1", 8765).manual is False

    empty = build_snapshot([], "", 8765)
    assert empty.selected is None and empty.url is None
    assert empty.signature == ("", "", 8765, ())


def test_network_snapshot_signature_changes_with_ip_and_port():
    base = [InterfaceInfo(name="eth0", ip="192.168.0.10", is_recommended=True)]
    a = build_snapshot(base, "", 8765)
    b = build_snapshot([InterfaceInfo(name="eth0", ip="192.168.0.11", is_recommended=True)], "", 8765)
    c = build_snapshot(base, "", 9000)
    assert a.signature != b.signature and a.signature != c.signature


def test_network_watcher_polls_and_notifies_on_change():
    state = {"interfaces": [InterfaceInfo(name="eth0", ip="192.168.0.10", is_recommended=True)], "port": 8765, "preferred": ""}

    def list_fn():
        return list(state["interfaces"])

    events = []
    watcher = NetworkWatcher(
        port_provider=lambda: state["port"],
        preferred_provider=lambda: state["preferred"],
        on_change=events.append,
        interval=60,
        list_fn=list_fn,
    )
    snap = watcher.poll_once()
    assert snap.url == "http://192.168.0.10:8765"
    assert len(events) == 1 and watcher.snapshot == snap
    watcher.poll_once()
    assert len(events) == 1  # nada mudou
    state["interfaces"] = [InterfaceInfo(name="eth0", ip="192.168.0.77", is_recommended=True)]
    snap = watcher.poll_once()
    assert snap.url == "http://192.168.0.77:8765"
    assert len(events) == 2
    # notify=False (usado pelo refresh manual do painel) não dispara callback
    state["port"] = 9000
    snap = watcher.poll_once(notify=False)
    assert snap.url == "http://192.168.0.77:9000" and len(events) == 2
    # exceção no callback não derruba o watcher
    watcher._on_change = lambda s: (_ for _ in ()).throw(RuntimeError("boom"))  # noqa: SLF001
    state["port"] = 9001
    assert watcher.poll_once().url == "http://192.168.0.77:9001"
