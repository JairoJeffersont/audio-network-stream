"""Trava de instância única baseada em arquivo com PID."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import psutil

from audio_network_stream.core.paths import config_dir

log = logging.getLogger("ans.lock")

_APP_MARKERS = ("audio_network_stream", "audionetworkstream", "audio-network-stream")


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="ascii").strip().splitlines()[0])
    except (OSError, ValueError):
        return None


def is_app_process(pid: int) -> bool:
    """True se o PID existe e parece ser outra instância deste aplicativo."""
    if pid <= 0:
        return False
    try:
        process = psutil.Process(pid)
        if not process.is_running():
            return False
        try:
            cmdline = " ".join(process.cmdline()).lower()
        except (psutil.AccessDenied, psutil.ZombieProcess):
            # Não conseguimos inspecionar: assume que é outra instância viva.
            return pid != os.getpid()
        normalized = cmdline.replace("\\", "/")
        return any(marker in normalized for marker in _APP_MARKERS)
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001
        return False


class InstanceLock:
    """Garante uma única instância do transmissor por diretório de configuração."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else config_dir() / "instance.lock"
        self.acquired = False

    def current_owner(self) -> int | None:
        pid = _read_pid(self.path)
        if pid is not None and pid != os.getpid() and is_app_process(pid):
            return pid
        return None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existing = self.current_owner()
        if existing is not None and existing != os.getpid():
            log.info("Outra instância já está em execução (PID %s)", existing)
            return False
        try:
            self.path.write_text(f"{os.getpid()}\n", encoding="ascii")
        except OSError as exc:
            log.warning("Não foi possível criar a trava de instância: %s", exc)
            return False
        self.acquired = True
        return True

    def release(self) -> None:
        if not self.acquired:
            return
        try:
            if _read_pid(self.path) == os.getpid():
                self.path.unlink(missing_ok=True)
        except OSError:
            pass
        self.acquired = False
