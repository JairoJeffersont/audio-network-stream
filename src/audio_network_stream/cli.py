"""Interface de linha de comando e ponto de entrada do aplicativo.

O uso normal é sem argumentos (atalho do menu Iniciar / launcher do desktop):
o servidor sobe, a bandeja do sistema é iniciada (quando disponível) e o painel
abre no navegador em ``http://localhost:8765``. O servidor continua ativo mesmo
se o navegador for fechado.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import webbrowser

from audio_network_stream import APP_NAME, __version__
from audio_network_stream.core.instance_lock import InstanceLock
from audio_network_stream.core.logging_setup import setup_logging
from audio_network_stream.core.paths import config_dir, is_frozen, web_dir

log = logging.getLogger("ans.cli")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audio-network-stream",
        description=(
            f"{APP_NAME} — transmita o áudio deste computador pela rede local e "
            "ouça em celulares, tablets e computadores pelo navegador."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Não abre o painel no navegador ao iniciar (usado na inicialização automática).",
    )
    parser.add_argument(
        "--no-tray",
        "--headless",
        dest="no_tray",
        action="store_true",
        help="Não exibe o ícone na bandeja do sistema; o painel continua no navegador.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Sobrescreve a porta HTTP apenas nesta execução (padrão: 8765).",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING"],
        default=None,
        help="Nível de detalhe dos logs.",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Apenas abre o painel de uma instância já em execução (se existir).",
    )
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="Mostra informações de ambiente (pastas, versão, portas) e encerra.",
    )
    return parser


def _show_error_dialog(title: str, message: str) -> None:
    """Em builds gráficos do Windows (sem console), exibe o erro em uma caixa de diálogo."""
    if sys.platform != "win32" or not (is_frozen() or sys.stderr is None):
        return
    try:
        import ctypes  # noqa: PLC0415

        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


def _diagnostics() -> int:
    from audio_network_stream.core.paths import logs_dir  # noqa: PLC0415

    try:
        web = web_dir()
    except Exception as exc:  # noqa: BLE001
        web = f"indisponível ({exc})"
    print(f"{APP_NAME} {__version__}")
    print(f"Python: {sys.version.split()[0]} ({sys.platform})")
    print(f"Configuração: {config_dir()}")
    print(f"Logs: {logs_dir()}")
    print(f"Interface web: {web}")
    print(f"Empacotado (PyInstaller): {'sim' if is_frozen() else 'não'}")
    return 0


def _open_existing_admin(port: int | None = None) -> None:
    """Abre o painel de uma instância já em execução (lida a porta do config.json)."""
    target_port = port or 8765
    try:
        from audio_network_stream.config.settings import ConfigStore  # noqa: PLC0415

        target_port = int(ConfigStore(config_dir() / "config.json").settings.server.port)
    except Exception:  # noqa: BLE001
        pass
    url = f"http://localhost:{target_port}/admin"
    with contextlib.suppress(Exception):
        webbrowser.open(url)
    print(f"O {APP_NAME} já está em execução. Painel: {url}")


async def _run_application(args: argparse.Namespace, log_file: str) -> int:
    from audio_network_stream.app import AppController  # noqa: PLC0415
    from audio_network_stream.tray.tray import TrayApplication  # noqa: PLC0415

    controller = AppController(
        auto_open_browser=not args.no_browser,
        port_override=args.port,
        log_file=log_file,
    )
    if args.log_level:
        controller.config.settings.log_level = args.log_level

    tray: TrayApplication | None = None
    if not args.no_tray:
        tray = TrayApplication(controller)
        # A bandeja é opcional: se não houver backend gráfico, o app segue normal.
        if not tray.start():
            tray = None
    try:
        await controller.run()
    except RuntimeError as exc:
        log.error("%s", exc)
        _show_error_dialog(
            f"{APP_NAME} — não foi possível iniciar",
            f"{exc}\n\nVerifique se outro programa está usando a porta ou altere a porta "
            "em Configurações > Servidor.",
        )
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        if tray is not None:
            tray.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.diagnostics:
        return _diagnostics()

    if args.port is not None and not (1024 <= args.port <= 65535):
        print("Erro: a porta deve estar entre 1024 e 65535.", file=sys.stderr)
        return 2

    # Console só existe em builds de terminal; no Windows gráfico (windowed) não há stderr.
    console = sys.stderr is not None and not (os.environ.get("ANS_NO_CONSOLE") == "1")
    try:
        log_file = setup_logging(
            level=args.log_level or "INFO",
            console=console,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Erro ao preparar os logs: {exc}", file=sys.stderr)
        return 1
    args._log_file = str(log_file)  # type: ignore[attr-defined]

    if args.open:
        _open_existing_admin(args.port)
        return 0

    lock = InstanceLock(config_dir() / "instance.lock")
    if not lock.acquire():
        if not args.no_browser:
            _open_existing_admin(args.port)
        else:
            print(f"O {APP_NAME} já está em execução.")
        return 0

    try:
        log.info("Iniciando %s %s (Python %s)", APP_NAME, __version__, sys.version.split()[0])
        return asyncio.run(_run_application(args, str(log_file)))
    except Exception as exc:  # noqa: BLE001
        log.exception("Erro fatal na aplicação")
        _show_error_dialog(f"{APP_NAME} — erro inesperado", f"{type(exc).__name__}: {exc}")
        print(f"Erro inesperado: {exc}", file=sys.stderr)
        return 1
    finally:
        lock.release()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
