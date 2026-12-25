"""Ícone e menu da bandeja do sistema usando pystray.

Windows: backend nativo (win32). Linux: AppIndicator/GTK quando disponível
(pacotes python3-gi + gir1.2-ayatanaappindicator3-0.1) ou XEmbed via python-xlib.
Se nenhum backend funcionar, o aplicativo continua rodando e o painel permanece
acessível pelo navegador — a falha é registrada no log, nunca silenciosa.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import threading
from pathlib import Path

from PIL import Image, ImageDraw

from audio_network_stream import APP_ID, APP_NAME

log = logging.getLogger("ans.tray")

_MENU_REFRESH_S = 2.0


def draw_tray_icon(size: int = 64, live: bool = False) -> Image.Image:
    """Desenha o ícone do aplicativo (barras de forma de onda em fundo escuro)."""
    scale = 4
    width = size * scale
    image = Image.new("RGBA", (width, width), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (0, 0, width - 1, width - 1), radius=int(width * 0.24), fill=(11, 18, 32, 255)
    )
    accent = (34, 211, 238, 255) if not live else (52, 211, 153, 255)
    bars = (0.26, 0.46, 0.72, 0.46, 0.26)
    bar_width = int(width * 0.09)
    gap = int(width * 0.055)
    total = len(bars) * bar_width + (len(bars) - 1) * gap
    start_x = (width - total) // 2
    center_y = width // 2
    for index, factor in enumerate(bars):
        half = int(width * 0.32 * factor)
        x0 = start_x + index * (bar_width + gap)
        draw.rounded_rectangle(
            (x0, center_y - half, x0 + bar_width, center_y + half),
            radius=bar_width // 2,
            fill=accent,
        )
    # ponto de "no ar" quando transmitindo
    if live:
        radius = int(width * 0.07)
        cx, cy = int(width * 0.80), int(width * 0.20)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(248, 113, 113, 255))
    return image.resize((size, size), Image.LANCZOS)


class TrayApplication:
    """Gerencia o ícone da bandeja e suas ações, delegando ao AppController."""

    def __init__(self, controller) -> None:  # noqa: ANN001
        self.controller = controller
        self.icon = None
        self._thread: threading.Thread | None = None
        self._pystray = None
        self._started = False
        self.failed = False

    # ------------------------------------------------------------------ ícone
    def _load_image(self) -> Image.Image:
        for candidate in (
            Path(self.controller.web_dir) / "static" / "icons" / "tray.png",
            Path(self.controller.web_dir) / "static" / "icons" / "icon-192.png",
        ):
            try:
                if candidate.is_file():
                    return Image.open(candidate).convert("RGBA")
            except Exception:  # noqa: BLE001
                continue
        return draw_tray_icon(64)

    def _is_live(self) -> bool:
        manager = self.controller.manager
        return bool(manager is not None and manager.streaming)

    def _build_menu(self, pystray):  # noqa: ANN001
        MenuItem = pystray.MenuItem
        Menu = pystray.Menu
        ctl = self.controller

        def manager_ready() -> bool:
            return ctl.manager is not None

        return Menu(
            MenuItem(lambda item: f"{APP_NAME} — {ctl.status_summary()}", None, enabled=False),
            Menu.SEPARATOR,
            MenuItem("Abrir painel de controle", self._action_open, default=True),
            MenuItem(
                "Iniciar transmissão",
                self._action_start,
                enabled=lambda item: manager_ready() and not ctl.manager.streaming,
            ),
            MenuItem(
                "Parar transmissão",
                self._action_stop,
                enabled=lambda item: manager_ready() and ctl.manager.streaming,
            ),
            MenuItem("Reiniciar servidor", self._action_restart, enabled=lambda item: manager_ready()),
            Menu.SEPARATOR,
            MenuItem("Sair", self._action_quit),
        )

    # ------------------------------------------------------------------ ações
    def _on_loop(self, coro_factory) -> None:  # noqa: ANN001
        loop = self.controller.loop
        if loop is None:
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(lambda: asyncio.create_task(coro_factory()))

    def _action_open(self, icon=None, item=None) -> None:  # noqa: ANN001
        self._on_loop(lambda: self.controller.open_browser(self.controller.admin_url))

    def _action_start(self, icon=None, item=None) -> None:  # noqa: ANN001
        async def _start() -> None:
            result = await self.controller.manager.start_stream()
            if not result.get("ok"):
                log.warning("Não foi possível iniciar a transmissão: %s", result.get("error"))

        self._on_loop(lambda: _start())

    def _action_stop(self, icon=None, item=None) -> None:  # noqa: ANN001
        self._on_loop(lambda: self.controller.manager.stop_stream())

    def _action_restart(self, icon=None, item=None) -> None:  # noqa: ANN001
        self.controller.request_restart("Reinício solicitado pela bandeja do sistema.")

    def _action_quit(self, icon=None, item=None) -> None:  # noqa: ANN001
        self.controller.request_shutdown_threadsafe()

    # ------------------------------------------------------------------ ciclo
    def _run(self) -> None:
        try:
            assert self.icon is not None
            self.icon.run()
        except Exception as exc:  # noqa: BLE001
            self.failed = True
            log.warning("Backend da bandeja do sistema falhou: %s", exc)

    def _refresh(self) -> None:
        icon = self.icon
        if icon is None or self.failed:
            return
        try:
            icon.title = f"{APP_NAME} — {self.controller.status_summary()}"
            icon.update_menu()
        except Exception:  # noqa: BLE001
            log.debug("Falha ao atualizar o menu da bandeja", exc_info=True)

    def _on_state_change(self) -> None:
        self._refresh()

    def _ticker(self) -> None:
        stop = self._ticker_stop
        while not stop.wait(_MENU_REFRESH_S):
            self._refresh()

    def start(self) -> bool:
        """Inicia a bandeja em thread dedicada. Devolve False se não houver backend."""
        if self._started:
            return True
        if sys.platform.startswith("linux") and os.environ.get("DISPLAY") is None and os.environ.get("WAYLAND_DISPLAY") is None:
            log.warning("Sem ambiente gráfico (DISPLAY/WAYLAND_DISPLAY ausentes); bandeja desativada.")
            return False
        try:
            import pystray  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Bandeja do sistema indisponível (%s). O painel continua acessível em %s",
                exc,
                self.controller.admin_url,
            )
            return False
        try:
            self._pystray = pystray
            self.icon = pystray.Icon(APP_ID, self._load_image(), APP_NAME, self._build_menu(pystray))
        except Exception as exc:  # noqa: BLE001
            log.warning("Não foi possível criar o ícone da bandeja (%s).", exc)
            self.icon = None
            return False
        self._ticker_stop = threading.Event()
        self._started = True
        self.controller.add_state_listener(self._on_state_change)
        self._thread = threading.Thread(target=self._run, name="ans-tray", daemon=True)
        self._thread.start()
        threading.Thread(target=self._ticker, name="ans-tray-refresh", daemon=True).start()
        log.info("Bandeja do sistema iniciada")
        return True

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self.controller.remove_state_listener(self._on_state_change)
        with contextlib.suppress(Exception):
            self._ticker_stop.set()
        icon = self.icon
        if icon is not None:
            with contextlib.suppress(Exception):
                icon.stop()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self.icon = None
        self._thread = None
