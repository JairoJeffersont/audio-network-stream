# -*- mode: python ; coding: utf-8 -*-
"""Spec compartilhado do PyInstaller para Linux e Windows (build em modo pasta).

Linux:   dist/audio-network-stream/audio-network-stream (+ _internal/)
Windows: dist/AudioNetworkStream/AudioNetworkStream.exe (+ _internal/)

Uso (a partir da raiz do repositório, com o venv ativo):
    pyinstaller --noconfirm --clean packaging/audio_network_stream.spec
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # SPECPATH = pasta packaging/
IS_WINDOWS = sys.platform == "win32"
APP_NAME = "AudioNetworkStream" if IS_WINDOWS else "audio-network-stream"

datas = [(str(ROOT / "web"), "web")]
binaries = []
hiddenimports = []

# Pacotes com dados, submódulos carregados dinamicamente ou extensões nativas.
for package in ("aiortc", "av", "pystray", "qrcode"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# Uvicorn carrega loops, protocolos, lifespans e middlewares por importlib.
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("websockets")
hiddenimports += collect_submodules("pystray")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_sansio_impl",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "audio_network_stream.cli",
    "audio_network_stream.audio.pulse",
    "audio_network_stream.audio.portaudio",
    "audio_network_stream.audio.windows_loopback",
]

# O Windows usa PyAudioWPatch (WASAPI loopback) e o backend win32 da bandeja.
if IS_WINDOWS:
    hiddenimports += collect_submodules("pyaudiowpatch")
    hiddenimports += ["pystray._win32"]

excludes = ["tkinter", "pytest", "playwright", "IPython", "matplotlib", "scipy", "pandas"]

a = Analysis(
    [str(ROOT / "packaging" / "entrypoint.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=not IS_WINDOWS,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "packaging" / "windows" / "app.ico") if IS_WINDOWS else None,
    version=str(ROOT / "packaging" / "windows" / "version_info.txt") if IS_WINDOWS else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
