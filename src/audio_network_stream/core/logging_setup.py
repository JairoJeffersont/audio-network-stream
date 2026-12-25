"""Configuração de logs: rotação em arquivo + console (quando disponível)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from audio_network_stream.core.paths import logs_dir

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
NOISY_LOGGERS = ("aiortc", "aioice", "websockets", "uvicorn", "uvicorn.error", "uvicorn.access", "PIL")


def setup_logging(level: str = "INFO", log_directory: Path | str | None = None, console: bool = True) -> Path:
    """Configura o logger raiz ``ans`` e devolve o caminho do arquivo de log."""
    directory = Path(log_directory) if log_directory else logs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    log_file = directory / "audio-network-stream.log"

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass

    formatter = logging.Formatter(LOG_FORMAT)
    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8", delay=True
    )
    file_handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if console and sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(getattr(logging, level.upper(), logging.INFO))
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    set_log_level(level)
    return log_file


def set_log_level(level: str = "INFO") -> None:
    """Ajusta o nível dos handlers já instalados e dos loggers de terceiros."""
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setLevel(numeric)
    # aiortc/websockets só aparecem em DEBUG (evita ruído em produção).
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG if numeric == logging.DEBUG else logging.WARNING)
    logging.getLogger("aioice").setLevel(logging.DEBUG if numeric == logging.DEBUG else logging.ERROR)
    logging.getLogger("pystray").setLevel(logging.WARNING)
