"""CLI, caminhos, logs, ícone/bandeja e ciclo de vida do AppController."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import types
from pathlib import Path

import pytest
from PIL import Image

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.app import AppController, platform_description
from audio_network_stream.cli import _diagnostics, build_parser, main
from audio_network_stream.core import paths
from audio_network_stream.core.logging_setup import set_log_level, setup_logging
from audio_network_stream.tray.tray import TrayApplication, draw_tray_icon
from conftest import FakeProvider, make_controller, running, wait_until


# --------------------------------------------------------------------------- CLI e caminhos
def test_build_parser_defaults_and_flags():
    parser = build_parser()
    args = parser.parse_args([])
    assert args.no_browser is False and args.no_tray is False
    assert args.port is None and args.open is False and args.diagnostics is False

    args = parser.parse_args(["--headless", "--no-browser", "--port", "9100", "--log-level", "DEBUG"])
    assert args.no_tray is True and args.no_browser is True
    assert args.port == 9100 and args.log_level == "DEBUG"
    assert parser.parse_args(["--no-tray"]).no_tray is True


def test_cli_version_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert APP_NAME in out and __version__ in out


def test_cli_rejects_invalid_port(capsys):
    assert main(["--port", "80"]) == 2
    assert "entre 1024 e 65535" in capsys.readouterr().err
    assert main(["--port", "70000"]) == 2


def test_diagnostics_prints_paths(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ANS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("ANS_LOG_DIR", str(tmp_path / "logs"))
    assert _diagnostics() == 0
    out = capsys.readouterr().out
    assert APP_NAME in out and __version__ in out
    assert str(tmp_path / "cfg") in out
    assert str(tmp_path / "logs") in out
    assert "Python:" in out


def test_paths_respect_environment_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.delenv("ANS_CONFIG_DIR", raising=False)
    monkeypatch.delenv("ANS_LOG_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert paths.config_dir() == tmp_path / "xdg-config" / "audio-network-stream"
    assert paths.logs_dir() == tmp_path / "xdg-state" / "audio-network-stream" / "logs"

    monkeypatch.setenv("ANS_CONFIG_DIR", str(tmp_path / "custom"))
    monkeypatch.setenv("ANS_LOG_DIR", str(tmp_path / "custom-logs"))
    assert paths.config_dir() == tmp_path / "custom"
    assert paths.logs_dir() == tmp_path / "custom-logs"


def test_paths_for_windows_and_macos(monkeypatch, tmp_path):
    monkeypatch.delenv("ANS_CONFIG_DIR", raising=False)
    monkeypatch.delenv("ANS_LOG_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setattr(sys, "platform", "win32")
    assert paths.config_dir() == tmp_path / "appdata" / "AudioNetworkStream"
    assert paths.logs_dir() == tmp_path / "localappdata" / "AudioNetworkStream" / "logs"

    monkeypatch.setattr(sys, "platform", "darwin")
    assert paths.config_dir() == Path.home() / "Library" / "Application Support" / "AudioNetworkStream"
    assert paths.logs_dir() == Path.home() / "Library" / "Logs" / "AudioNetworkStream"


def test_web_dir_override_and_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("ANS_WEB_DIR", str(tmp_path / "nao-existe"))
    with pytest.raises(FileNotFoundError):
        paths.web_dir()
    monkeypatch.setenv("ANS_WEB_DIR", str(tmp_path))
    assert paths.web_dir() == tmp_path


def test_web_dir_resolves_project_assets():
    web = paths.web_dir()
    assert (web / "admin" / "index.html").is_file()
    assert (web / "client" / "index.html").is_file()
    assert (web / "sw.js").is_file()
    assert (web / "manifest.json").is_file()


def test_web_dir_frozen_lookup(monkeypatch, tmp_path):
    bundle = tmp_path / "bundle"
    (bundle / "web" / "admin").mkdir(parents=True)
    (bundle / "web" / "client").mkdir(parents=True)
    (bundle / "web" / "admin" / "index.html").write_text("admin", encoding="utf-8")
    (bundle / "web" / "client" / "index.html").write_text("client", encoding="utf-8")
    monkeypatch.delenv("ANS_WEB_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "bin" / "audio-network-stream"))
    assert paths.web_dir() == bundle / "web"
    assert paths.resources_dir() == bundle


def test_platform_description():
    assert sys.platform in platform_description()
    assert f"Python {sys.version_info.major}.{sys.version_info.minor}" in platform_description()


# --------------------------------------------------------------------------- logs
def test_setup_logging_writes_rotating_file(tmp_path):
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    try:
        log_file = setup_logging(level="DEBUG", log_directory=tmp_path, console=False)
        assert log_file == tmp_path / "audio-network-stream.log"
        logging.getLogger("ans.test").debug("mensagem de teste 123")
        for handler in root.handlers:
            handler.flush()
        content = log_file.read_text(encoding="utf-8")
        assert "mensagem de teste 123" in content
        assert "ans.test" in content
        assert logging.getLogger("uvicorn").level == logging.DEBUG
        set_log_level("WARNING")
        assert logging.getLogger("uvicorn").level == logging.WARNING
        assert logging.getLogger("aioice").level == logging.ERROR
        assert all(handler.level == logging.WARNING for handler in root.handlers)
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in old_handlers:
            root.addHandler(handler)


# --------------------------------------------------------------------------- ícone e bandeja
def test_draw_tray_icon():
    off = draw_tray_icon(64, live=False)
    on = draw_tray_icon(64, live=True)
    assert off.size == (64, 64) and on.size == (64, 64)
    assert off.mode == "RGBA" and on.mode == "RGBA"
    # canto transparente e centro colorido; cor muda entre parado/ao vivo
    assert off.getpixel((0, 0)) == (0, 0, 0, 0)
    assert off.getpixel((32, 32)) != on.getpixel((32, 32))
    assert draw_tray_icon(16).size == (16, 16)


def test_tray_start_without_display_returns_false(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    ctl = make_controller(tmp_path)
    tray = TrayApplication(ctl)
    assert tray.start() is False
    assert tray._started is False  # noqa: SLF001
    tray.stop()  # idempotente


def test_tray_start_returns_false_when_pystray_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setitem(sys.modules, "pystray", None)  # força ImportError
    ctl = make_controller(tmp_path)
    tray = TrayApplication(ctl)
    assert tray.start() is False
    tray.stop()


def _fake_pystray():
    class FakeIcon:
        instances = []

        def __init__(self, name, image, title, menu):
            self.name = name
            self.image = image
            self.title = title
            self.menu = menu
            self.updates = 0
            self.stopped = threading.Event()
            FakeIcon.instances.append(self)

        def run(self):
            self.stopped.wait(5)

        def stop(self):
            self.stopped.set()

        def update_menu(self):
            self.updates += 1

    class FakeMenuItem:
        def __init__(self, text, action, enabled=True, default=False):
            self.text = text
            self.action = action
            self.enabled = enabled
            self.default = default

        @property
        def label(self):
            return self.text(self) if callable(self.text) else self.text

    class FakeMenu(list):
        SEPARATOR = object()

        def __init__(self, *items):
            super().__init__(items)

    mod = types.SimpleNamespace(Icon=FakeIcon, MenuItem=FakeMenuItem, Menu=FakeMenu)
    return mod, FakeIcon


def test_tray_start_with_fake_pystray_builds_menu_and_actions(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    fake, FakeIcon = _fake_pystray()
    monkeypatch.setitem(sys.modules, "pystray", fake)
    ctl = make_controller(tmp_path)
    tray = TrayApplication(ctl)
    try:
        assert tray.start() is True
        assert tray.start() is True  # idempotente
        icon = FakeIcon.instances[0]
        labels = [item.label if isinstance(item, fake.MenuItem) else "---" for item in icon.menu]
        assert any("Audio Network Stream" in lbl for lbl in labels if isinstance(lbl, str))
        assert "Abrir painel de controle" in labels
        assert "Iniciar transmissão" in labels
        assert "Parar transmissão" in labels
        assert "Reiniciar servidor" in labels
        assert "Sair" in labels
        # sem controlador iniciado, os itens que dependem do manager ficam desabilitados
        by_label = {item.label: item for item in icon.menu if isinstance(item, fake.MenuItem)}
        assert by_label["Abrir painel de controle"].default is True
        assert by_label["Iniciar transmissão"].enabled(by_label["Iniciar transmissão"]) is False

        opened = []
        ctl.browser_opener = opened.append
        by_label["Abrir painel de controle"].action(icon, by_label["Abrir painel de controle"])
        assert opened == []  # sem loop em execução, a ação é ignorada com segurança
        tray._refresh()  # noqa: SLF001
        assert icon.updates >= 1
        assert "Audio Network Stream" in icon.title
        # estado do ícone carregado do web real (imagem RGBA)
        assert isinstance(tray._load_image(), Image.Image)  # noqa: SLF001
        assert tray._is_live() is False  # noqa: SLF001
    finally:
        tray.stop()
    assert tray._started is False  # noqa: SLF001


def test_tray_actions_dispatch_to_controller_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    fake, FakeIcon = _fake_pystray()
    monkeypatch.setitem(sys.modules, "pystray", fake)
    ctl = make_controller(tmp_path)
    tray = TrayApplication(ctl)
    calls = []
    monkeypatch.setattr(ctl, "request_restart", lambda reason="": calls.append(("restart", reason)))
    monkeypatch.setattr(ctl, "request_shutdown_threadsafe", lambda: calls.append(("shutdown", None)))
    tray._action_restart()  # noqa: SLF001
    tray._action_quit()  # noqa: SLF001
    assert calls[0][0] == "restart" and calls[1] == ("shutdown", None)


# --------------------------------------------------------------------------- AppController
async def test_controller_lifecycle_and_summary(tmp_path):
    providers = [FakeProvider()]
    ctl = make_controller(tmp_path / "ctl", providers=providers)
    assert ctl.status_summary() == "Iniciando…"
    await ctl.start()
    await ctl.manager.wait_ready()
    try:
        assert ctl.port != 0 and ctl.server_running is True
        assert ctl.admin_url == f"http://localhost:{ctl.port}/admin"
        assert ctl.client_url and ctl.client_url.startswith("http://") and ctl.client_url.endswith(f":{ctl.port}")
        assert ctl.status_summary() == "Parado"
        await ctl.start()  # idempotente
        assert ctl.manager.streaming is False
        # preview de VU ligado por padrão: captura aberta mesmo parado
        await wait_until(lambda: ctl.manager.stream_status()["capture_active"] is True)
        result = await ctl.manager.start_stream()
        assert result["ok"] is True
        assert ctl.status_summary() == "No ar — 0 cliente(s)"
        assert ctl.manager.stream_status()["state"] == "live"
        await ctl.manager.stop_stream()
        assert ctl.status_summary() == "Parado"
        assert ctl.manager.stream_status()["state"] == "stopped"
    finally:
        await ctl.shutdown()
        await ctl.shutdown()  # idempotente
    assert ctl.server_running is False
    assert ctl.manager.streaming is False


async def test_controller_saves_and_resumes_stream_on_next_start(tmp_path):
    config_path = tmp_path / "resume" / "config.json"
    first = make_controller(tmp_path / "resume", providers=[FakeProvider()])
    async with running(first):
        assert (await first.manager.start_stream())["ok"] is True
        assert first.config.stream_was_running is True
    # o arquivo guarda o estado de runtime
    import json

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    assert raw["_runtime"]["stream_was_running"] is True
    assert raw["_runtime"]["last_stream_device_id"] == "pulse:fake.monitor"

    provider = FakeProvider()
    second = make_controller(tmp_path / "resume", providers=[provider])
    async with running(second):
        # a configuração inicial retoma a transmissão automaticamente
        await wait_until(lambda: second.manager.streaming is True, timeout=5)
        assert second.manager.stream_status()["state"] == "live"
        assert second.config.settings.audio.device_id == "pulse:fake.monitor"
        assert provider.opened  # reabriu a captura

    # desligar a retomada automática impede o reinício
    third = make_controller(tmp_path / "resume2", providers=[FakeProvider()])
    async with running(third):
        await third.manager.start_stream()
        third.config.settings.audio.resume_stream_on_start = False
        third.config.save()
    fourth = make_controller(tmp_path / "resume2", providers=[FakeProvider()])
    async with running(fourth):
        await asyncio.sleep(0.2)
        assert fourth.manager.streaming is False


async def test_capture_failure_and_automatic_recovery(tmp_path):
    provider = FakeProvider()
    ctl = make_controller(tmp_path / "recover", providers=[provider], stats_interval=0.1)
    async with running(ctl):
        result = await ctl.manager.start_stream()
        assert result["ok"] is True
        assert len(provider.captures) == 1
        first_capture = provider.captures[0]
        await wait_until(lambda: ctl.hub.vu.snapshot()["active"] is True)

        # simula queda da captura: o callback de erro do capturador chega ao manager
        first_capture.stop()
        ctl.manager._on_capture_error(ctl.manager._capture_generation, "queda simulada da fonte")  # noqa: SLF001

        assert ctl.manager.stream_status()["state"] == "reconnecting"
        assert ctl.manager.stream_status()["error"] == "queda simulada da fonte"
        assert ctl.status_summary() == "Reconectando a fonte de áudio…"

        # o retry automático (1 s) reabre a captura e volta ao ar
        await wait_until(lambda: ctl.manager.stream_status()["state"] == "live", timeout=6)
        assert len(provider.captures) == 2
        assert ctl.manager.streaming is True
        await wait_until(lambda: ctl.hub.vu.snapshot()["active"] is True and ctl.hub.vu.snapshot()["silent"] is False)


async def test_capture_real_failure_through_fake_capture(tmp_path):
    """A falha vem do próprio FakeCapture (thread de captura chamando on_error)."""
    provider = FakeProvider(fail_after=0.25)
    ctl = make_controller(tmp_path / "realfail", providers=[provider], stats_interval=0.1)
    async with running(ctl):
        assert (await ctl.manager.start_stream())["ok"] is True
        await wait_until(lambda: ctl.manager.stream_status()["state"] == "reconnecting", timeout=5)
        assert "falha simulada na captura" in (ctl.manager.stream_status()["error"] or "")
        # permite que a próxima captura funcione e aguarda a recuperação automática
        provider.fail_after = None
        await wait_until(lambda: ctl.manager.stream_status()["state"] == "live", timeout=6)


async def test_capture_open_failure_reports_capture_error(tmp_path):
    provider = FakeProvider(fail_open=True)
    ctl = make_controller(tmp_path / "failopen", providers=[provider])
    async with running(ctl):
        result = await ctl.manager.start_stream()
        assert result["ok"] is False
        assert "Não foi possível capturar de" in result["error"]
        status = ctl.manager.stream_status()
        assert status["streaming"] is False
        assert status["state"] == "capture_error"
        assert "fonte indisponível" in status["error"]
        assert ctl.status_summary() == "Erro na fonte de áudio"


async def test_no_audio_devices_available(tmp_path):
    class EmptyProvider(FakeProvider):
        def list_devices(self):
            return []

    ctl = make_controller(tmp_path / "empty", providers=[EmptyProvider()])
    async with running(ctl):
        result = await ctl.manager.start_stream()
        assert result["ok"] is False
        assert "Nenhum dispositivo de áudio disponível" in result["error"]
        assert ctl.manager.stream_status()["streaming"] is False


async def test_controller_rejects_invalid_port_override(tmp_path):
    with pytest.raises(ValueError):
        AppController(
            config_path=tmp_path / "config.json",
            providers=[FakeProvider()],
            port_override=80,
            auto_open_browser=False,
            web_assets=paths.web_dir(),
        )


async def test_controller_start_fails_when_port_is_in_use(tmp_path):
    import socket

    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("0.0.0.0", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]
    try:
        ctl = AppController(
            config_path=tmp_path / "busy" / "config.json",
            providers=[FakeProvider()],
            platform="linux",
            auto_open_browser=False,
            port_override=busy_port,
            web_assets=paths.web_dir(),
            device_poll_interval=5,
        )
        with pytest.raises(RuntimeError, match="porta"):
            await ctl.start()
        # a aplicação precisa ficar em estado limpo após a falha
        assert ctl.server_running is False
        assert ctl.manager._started is False  # noqa: SLF001
    finally:
        blocker.close()


async def test_controller_auto_opens_browser_only_when_enabled(tmp_path):
    opened: list[str] = []
    ctl = make_controller(tmp_path / "open", browser_opener=opened.append)
    ctl.auto_open_browser = True
    ctl.config.settings.server.open_browser = True
    async with running(ctl):
        await wait_until(lambda: len(opened) == 1, timeout=3)
        assert opened[0] == ctl.admin_url

    opened.clear()
    ctl2 = make_controller(tmp_path / "closed", browser_opener=opened.append)
    ctl2.auto_open_browser = True
    ctl2.config.settings.server.open_browser = False
    async with running(ctl2):
        await asyncio.sleep(0.1)
        assert opened == []


async def test_network_snapshot_is_published_and_refresh_works(tmp_path):
    ctl = make_controller(tmp_path / "net")
    async with running(ctl):
        assert ctl.network is not None
        snapshot = ctl.manager.snapshot()
        assert snapshot["network"]["selected"] is not None
        before = ctl.network
        refreshed = ctl.refresh_network()
        assert refreshed.to_dict() == ctl.network.to_dict()
        assert ctl.network is not before  # nova instância, mesmo conteúdo
        assert ctl.manager.snapshot()["network"]["url"] == refreshed.url
