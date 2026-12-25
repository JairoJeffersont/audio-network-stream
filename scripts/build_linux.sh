#!/usr/bin/env bash
# Gera o executável Linux (PyInstaller, modo pasta) em dist/audio-network-stream/.
#
# Uso: scripts/build_linux.sh
# Requer o venv de desenvolvimento criado com: pip install -e ".[dev]"
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${VENV:-$ROOT/.venv}"
PY="$VENV/bin/python"

if [ ! -x "$PY" ]; then
  echo "ERRO: venv não encontrado em $VENV. Crie com: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

cd "$ROOT"
VERSION="$("$PY" -c 'from audio_network_stream import __version__; print(__version__)')"
echo "==> Construindo Audio Network Stream $VERSION com PyInstaller"
"$PY" -m PyInstaller \
  --noconfirm --clean \
  --workpath "$ROOT/build/pyinstaller" \
  --distpath "$ROOT/dist" \
  "$ROOT/packaging/audio_network_stream.spec"

BIN="$ROOT/dist/audio-network-stream/audio-network-stream"
if [ ! -x "$BIN" ]; then
  echo "ERRO: binário não foi gerado em $BIN" >&2
  exit 1
fi

echo "==> Verificando o binário gerado"
"$BIN" --version
du -sh "$ROOT/dist/audio-network-stream"
echo "OK: $BIN"
