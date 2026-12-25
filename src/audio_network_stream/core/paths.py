"""Resolução de caminhos de configuração, logs e recursos web.

Funciona tanto no código-fonte quanto dentro de um executável PyInstaller
(``sys.frozen``). Variáveis de ambiente ``ANS_CONFIG_DIR``, ``ANS_LOG_DIR`` e
``ANS_WEB_DIR`` permitem redirecionar os diretórios (útil em testes e uso portátil).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from audio_network_stream import APP_ID

WINDOWS_APP_DIR = "AudioNetworkStream"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def config_dir() -> Path:
    override = os.environ.get("ANS_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / WINDOWS_APP_DIR
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / WINDOWS_APP_DIR
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_ID


def logs_dir() -> Path:
    override = os.environ.get("ANS_LOG_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / WINDOWS_APP_DIR / "logs"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / WINDOWS_APP_DIR
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / APP_ID / "logs"


def web_dir() -> Path:
    """Diretório com os arquivos estáticos da interface web."""
    override = os.environ.get("ANS_WEB_DIR")
    if override:
        path = Path(override).expanduser()
        if path.is_dir():
            return path
        raise FileNotFoundError(f"ANS_WEB_DIR aponta para um diretório inexistente: {path}")

    candidates: list[Path] = []
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "web")
        exe_dir = Path(sys.executable).resolve().parent
        candidates += [exe_dir / "web", exe_dir.parent / "web", exe_dir.parent / "Resources" / "web"]

    here = Path(__file__).resolve()
    candidates += [parent / "web" for parent in here.parents]

    for candidate in candidates:
        if (candidate / "client" / "index.html").is_file() and (candidate / "admin" / "index.html").is_file():
            return candidate
    raise FileNotFoundError("Não foi possível localizar o diretório 'web' com os arquivos da interface.")


def resources_dir() -> Path:
    """Diretório de recursos empacotados (ícones, etc.)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    # código-fonte: raiz do repositório
    return Path(__file__).resolve().parents[3]
