"""Controlador da aplicação: ciclo de vida do servidor, rede, sessões e integração com a bandeja."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import socket
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

import uvicorn

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.audio.base import DeviceProvider
from audio_network_stream.audio.devices import DeviceManager
from audio_network_stream.audio.pipeline import AudioHub
from audio_network_stream.config.settings import ConfigStore, resolve_quality
from audio_network_stream.core.paths import web_dir
from audio_network_stream.core.security import TokenManager
from audio_network_stream.network.interfaces import NetworkSnapshot, NetworkWatcher
from audio_network_stream.server.http import create_app
from audio_network_stream.streaming.manager import StreamManager

log = logging.getLogger("ans.app")


class AppController:
    """Orquestra configuração, pipeline, servidor HTTP, rede e encerramento."""

    def __init__(
        self,
        *,
        config_path: str | Path | None = None,
        providers: list[DeviceProvider] | None = None,
        platform: str | None = None,
        auto_open_browser: bool = True,
        browser_opener: Callable[[str], object] | None = None,
        port_override: int | None = None,
        log_file: str = "",
        device_poll_interval: float = 2.0,
        stats_interval: float = 2.0,
        vu_interval: float = 0.05,
        idle_timeout: float = 300.0,
        disconnect_grace: float = 10.0,
        network_poll_interval: float = 2.0,
        web_assets: str | Path | None = None,
    ) -> None:
        self.config = ConfigStore(config_path)
        self.config.load_runtime()
        if port_override is not None:
            if not (1024 <= int(port_override) <= 65535):
                raise ValueError("A porta deve estar entre 1024 e 65535.")
            self.config.settings.server.port = int(port_override)
        self.platform = platform or sys.platform
        self.devices = DeviceManager(providers=providers, platform=platform)
        self.web_dir = Path(web_assets) if web_assets else web_dir()
        self.auto_open_browser = auto_open_browser
        self.browser_opener = browser_opener or webbrowser.open
        self.log_file = log_file
        self.device_poll_interval = device_poll_interval
        self.stats_interval = stats_interval
        self.vu_interval = vu_interval
        self.idle_timeout = idle_timeout
        self.disconnect_grace = disconnect_grace
        self.network_poll_interval = network_poll_interval

        secret_path = self.config.path.parent / "secret.key"
        self.tokens = TokenManager(secret_path, self.config.settings.security.session_ttl_hours * 3600)

        self.loop: asyncio.AbstractEventLoop | None = None
        self.hub: AudioHub | None = None
        self.manager: StreamManager | None = None
        self.fastapi_app = None
        self.network: NetworkSnapshot | None = None
        self.network_watcher: NetworkWatcher | None = None
        self.server_error = ""
        self.started_at: float | None = None
        self._last_good_port: int | None = None

        self._server: uvicorn.Server | None = None
        self._server_task: asyncio.Task | None = None
        self._restart_task: asyncio.Task | None = None
        self._restart_lock: asyncio.Lock | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._state_listeners: list[Callable[[], None]] = []
        self._started = False
        self._shutting_down = False

    # ------------------------------------------------------------------ propriedades
    @property
    def port(self) -> int:
        return int(self.config.settings.server.port)

    @property
    def client_url(self) -> str | None:
        return self.network.url if self.network else None

    @property
    def admin_url(self) -> str:
        return f"http://localhost:{self.port}/admin"

    @property
    def server_running(self) -> bool:
        return bool(self._server is not None and getattr(self._server, "started", False))

    def add_state_listener(self, callback: Callable[[], None]) -> None:
        self._state_listeners.append(callback)

    def remove_state_listener(self, callback: Callable[[], None]) -> None:
        with contextlib.suppress(ValueError):
            self._state_listeners.remove(callback)

    def _notify_state_listeners(self) -> None:
        for callback in list(self._state_listeners):
            try:
                callback()
            except Exception:  # noqa: BLE001
                log.debug("Erro em listener de estado", exc_info=True)

    # ------------------------------------------------------------------ ciclo de vida
    async def start(self) -> None:
        if self._started:
            return
        self.loop = asyncio.get_running_loop()
        self._restart_lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()
        settings = self.config.settings
        self.tokens.ttl_seconds = settings.security.session_ttl_hours * 3600

        self.hub = AudioHub(resolve_quality(settings.quality), self.loop)
        self.manager = StreamManager(
            self.config,
            self.devices,
            self.hub,
            platform=self.platform,
            on_state_change=self._notify_state_listeners,
            log_file=self.log_file,
            device_poll_interval=self.device_poll_interval,
            stats_interval=self.stats_interval,
            vu_interval=self.vu_interval,
            idle_timeout=self.idle_timeout,
            disconnect_grace=self.disconnect_grace,
        )
        self.network_watcher = NetworkWatcher(
            port_provider=lambda: self.port,
            preferred_provider=lambda: self.config.settings.network.interface,
            on_change=self._on_network_change_thread,
            interval=self.network_poll_interval,
        )
        self.fastapi_app = create_app(self)
        self.started_at = time.time()
        self._started = True
        try:
            await self.manager.start()
            self.refresh_network()
            self.network_watcher.start()
            await self._spawn_server()
            self._last_good_port = self.port
        except Exception as exc:
            log.error("Falha ao iniciar a aplicação: %s", exc)
            self._started = False
            with contextlib.suppress(Exception):
                await self.manager.stop()
            if self.network_watcher is not None:
                self.network_watcher.stop()
            raise
        log.info(
            "%s %s pronta — painel: %s | clientes: %s",
            APP_NAME, __version__, self.admin_url, self.client_url or "sem rede",
        )
        self._notify_state_listeners()
        if self.auto_open_browser and self.config.settings.server.open_browser:
            await self.open_browser(self.admin_url)

    async def open_browser(self, url: str) -> None:
        def _open() -> None:
            try:
                self.browser_opener(url)
            except Exception:  # noqa: BLE001
                log.exception("Não foi possível abrir o navegador em %s", url)

        try:
            await asyncio.to_thread(_open)
        except Exception:  # noqa: BLE001
            log.debug("Falha ao abrir navegador", exc_info=True)

    def request_shutdown(self) -> None:
        if self._shutdown_event is not None:
            self._shutdown_event.set()

    def request_shutdown_threadsafe(self) -> None:
        loop = self.loop
        if loop is None:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self.request_shutdown)

    async def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        log.info("Encerrando a aplicação…")
        try:
            task = self._restart_task
            if task is not None and not task.done():
                task.cancel()
            if self.network_watcher is not None:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(self.network_watcher.stop)
            if self.manager is not None:
                with contextlib.suppress(Exception):
                    await self.manager.stop()
            with contextlib.suppress(Exception):
                await self._stop_server(close_sessions=False)
        finally:
            self._started = False
            self._shutting_down = False
            self._notify_state_listeners()
            log.info("Aplicação encerrada")

    async def run(self) -> None:
        """Executa até que o encerramento seja solicitado (bandeja, sinal ou API)."""
        loop = asyncio.get_running_loop()
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(sig, self._on_signal)
        try:
            await self.start()
            assert self._shutdown_event is not None
            await self._shutdown_event.wait()
        finally:
            await self.shutdown()

    def _on_signal(self) -> None:
        log.info("Sinal de encerramento recebido")
        self.request_shutdown()

    # ------------------------------------------------------------------ servidor HTTP
    async def _spawn_server(self) -> None:
        settings = self.config.settings.server
        bind_host, port = settings.bind_host, self.port
        # O socket é criado aqui (em vez de deixar o uvicorn criar) para que uma
        # porta ocupada vire uma exceção tratável em vez de o uvicorn chamar
        # sys.exit(), o que derrubaria o loop asyncio e o processo.
        family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
                if exclusive is not None:
                    with contextlib.suppress(OSError):
                        sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((bind_host, port))
                sock.listen(2048)
                sock.setblocking(False)
            except OSError as exc:
                raise RuntimeError(
                    f"Não foi possível escutar em {bind_host}:{port} ({exc}). "
                    "A porta pode estar em uso por outro programa."
                ) from exc
            config = uvicorn.Config(
                self.fastapi_app,
                host=bind_host,
                port=port,
                log_config=None,
                access_log=False,
                lifespan="off",
                loop="asyncio",
                ws="websockets-sansio",
                ws_max_size=64 * 1024,
                timeout_graceful_shutdown=2,
                server_header=False,
                proxy_headers=False,
            )
            server = uvicorn.Server(config)
            server.install_signal_handlers = lambda: None  # o controlador cuida dos sinais
            task = asyncio.create_task(server.serve(sockets=[sock]), name="ans-uvicorn")
        except BaseException:
            with contextlib.suppress(OSError):
                sock.close()
            raise
        # A partir daqui o uvicorn é dono do socket e o fecha ao encerrar.
        deadline = time.monotonic() + 10.0
        while not server.started and not task.done() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        if not server.started:
            detail = "tempo esgotado aguardando o servidor iniciar"
            if task.done():
                exc: BaseException | None = None
                try:
                    exc = task.exception()
                except BaseException as base_exc:  # noqa: BLE001
                    exc = base_exc
                detail = f"{type(exc).__name__}: {exc}" if exc is not None else "o servidor encerrou durante a inicialização"
                with contextlib.suppress(OSError):
                    sock.close()
            else:
                server.should_exit = True
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2.0)
            raise RuntimeError(
                f"Não foi possível escutar em {bind_host}:{port} ({detail}). "
                "A porta pode estar em uso por outro programa."
            )
        self._server = server
        self._server_task = task
        self.server_error = ""
        log.info("Servidor HTTP ativo na porta %s (bind %s)", self.port, bind_host)

    async def _stop_server(
        self,
        *,
        close_sessions: bool = True,
        reason: str = "O servidor está sendo reiniciado. Reconectando…",
        code: str = "server_restart",
        ws_code: int = 1012,
    ) -> None:
        server, task = self._server, self._server_task
        self._server = None
        self._server_task = None
        if close_sessions and self.manager is not None:
            with contextlib.suppress(Exception):
                await self.manager.close_all_sessions(reason=reason, code=code, ws_code=ws_code)
        if server is None:
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            return
        server.should_exit = True
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=6.0)
            except TimeoutError:
                log.warning("Servidor HTTP não encerrou a tempo; cancelando")
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            except Exception:  # noqa: BLE001
                log.debug("Erro ao encerrar servidor HTTP", exc_info=True)
        log.info("Servidor HTTP encerrado")

    def request_restart(self, reason: str = "") -> None:
        """Agenda um reinício do servidor (pode ser chamado de qualquer thread)."""
        loop = self.loop
        if loop is None:
            return

        def _schedule() -> None:
            if self._restart_task is not None and not self._restart_task.done():
                return
            self._restart_task = asyncio.create_task(self._delayed_restart(reason), name="ans-restart")

        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_schedule)

    async def _delayed_restart(self, reason: str) -> None:
        await asyncio.sleep(0.35)  # dá tempo de a resposta HTTP chegar ao navegador
        await self.restart_server(reason)

    async def restart_server(self, reason: str = "") -> bool:
        """Reinicia o servidor HTTP (mantendo a captura e retomando os clientes)."""
        if self._restart_lock is None:
            return False
        async with self._restart_lock:
            if not self._started or self._shutting_down:
                return False
            log.info("Reiniciando servidor HTTP%s", f": {reason}" if reason else "")
            await self._stop_server(
                close_sessions=True,
                reason="O servidor está sendo reiniciado. Reconectando…",
                code="server_restart",
                ws_code=1012,
            )
            try:
                await self._spawn_server()
                self._last_good_port = self.port
            except Exception as exc:  # noqa: BLE001
                log.error("Falha ao reiniciar o servidor: %s", exc)
                self.server_error = str(exc)
                if self._last_good_port and self.port != self._last_good_port:
                    log.warning("Restaurando a porta anterior (%s) para manter o painel acessível", self._last_good_port)
                    self.config.settings.server.port = self._last_good_port
                    with contextlib.suppress(Exception):
                        self.config.save()
                    if self.manager is not None:
                        self.manager.broadcast_admin(
                            {"type": "settings", "settings": self.config.settings.public_dict()}
                        )
                    try:
                        await self._spawn_server()
                        self.server_error = ""
                    except Exception as fallback_exc:  # noqa: BLE001
                        log.error("Também não foi possível restaurar a porta anterior: %s", fallback_exc)
                        self.server_error = str(fallback_exc)
                self._notify_state_listeners()
                if not self.server_running:
                    return False
            if self.network_watcher is not None:
                self.refresh_network()
            self._notify_state_listeners()
            log.info("Servidor HTTP reiniciado — painel: %s", self.admin_url)
            return True

    # ------------------------------------------------------------------ rede
    def _on_network_change_thread(self, snapshot: NetworkSnapshot) -> None:
        loop = self.loop
        if loop is None:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._apply_network_snapshot, snapshot)

    def _apply_network_snapshot(self, snapshot: NetworkSnapshot) -> None:
        previous = self.network
        self.network = snapshot
        if self.manager is not None:
            self.manager.set_network_snapshot(snapshot)
        if previous is None or previous.signature != snapshot.signature:
            log.info("Endereço de acesso: %s", snapshot.url or "nenhuma interface de rede disponível")
        self._notify_state_listeners()

    def refresh_network(self) -> NetworkSnapshot:
        """Recalcula interfaces/IP selecionado agora e publica no painel."""
        assert self.network_watcher is not None
        snapshot = self.network_watcher.poll_once(notify=False)
        self._apply_network_snapshot(snapshot)
        return snapshot

    def status_summary(self) -> str:
        """Texto curto de status para a bandeja do sistema."""
        if self.manager is None:
            return "Iniciando…"
        if self.server_error and not self.server_running:
            return "Servidor indisponível"
        status = self.manager.stream_status()
        state = status["state"]
        if state == "live":
            return f"No ar — {status['clients']} cliente(s)"
        if state == "reconnecting":
            return "Reconectando a fonte de áudio…"
        if state == "capture_error":
            return "Erro na fonte de áudio"
        return "Parado"


def platform_description() -> str:
    return f"{sys.platform} / Python {sys.version_info.major}.{sys.version_info.minor}"
