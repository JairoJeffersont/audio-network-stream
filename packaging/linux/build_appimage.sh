#!/usr/bin/env bash
# Constrói um AppImage x86_64 a partir do build PyInstaller.
#
# Uso: packaging/linux/build_appimage.sh [--no-build]
#   --no-build  reaproveita dist/audio-network-stream se já existir
#
# Requer acesso à internet na primeira execução para baixar o appimagetool
# (https://github.com/AppImage/AppImageKit/releases/tag/continuous), salvo se
# APPIMAGETOOL=/caminho/para/appimagetool já estiver definido.
# Saída: dist/AudioNetworkStream-<versão>-x86_64.AppImage
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="${VENV:-$ROOT/.venv}"
PY="$VENV/bin/python"
LINUX_DIR="$ROOT/packaging/linux"

BUILD=1
if [ "${1:-}" = "--no-build" ]; then
  BUILD=0
fi

cd "$ROOT"
VERSION="$("$PY" -c 'from audio_network_stream import __version__; print(__version__)')"
BIN="$ROOT/dist/audio-network-stream/audio-network-stream"
if [ "$BUILD" = "1" ]; then
  "$ROOT/scripts/build_linux.sh"
elif [ ! -x "$BIN" ]; then
  echo "ERRO: $BIN não existe; rode sem --no-build." >&2
  exit 1
fi

TOOLS="$ROOT/build/tools"
TOOL="${APPIMAGETOOL:-$TOOLS/appimagetool-x86_64.AppImage}"
if [ ! -x "$TOOL" ]; then
  mkdir -p "$TOOLS"
  echo "==> Baixando appimagetool para $TOOL"
  curl -fsSL --retry 3 -o "$TOOL" \
    "https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage"
  chmod +x "$TOOL"
fi

APPDIR="$ROOT/build/appimage/AudioNetworkStream.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin"
cp -a "$ROOT/dist/audio-network-stream/." "$APPDIR/usr/bin/"
ln -s "usr/bin/audio-network-stream" "$APPDIR/AppRun"
cp "$LINUX_DIR/audio-network-stream.desktop" "$APPDIR/audio-network-stream.desktop"
cp "$LINUX_DIR/audio-network-stream-512.png" "$APPDIR/audio-network-stream.png"
ln -s "audio-network-stream.png" "$APPDIR/.DirIcon"

OUT="$ROOT/dist/AudioNetworkStream-${VERSION}-x86_64.AppImage"
rm -f "$OUT"
echo "==> Gerando AppImage $OUT"
# --appimage-extract-and-run dispensa FUSE no ambiente de build.
# APPIMAGE_EXTRACT_AND_RUN também é lido pelo appimagetool ao baixar o runtime.
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$TOOL" --appimage-extract-and-run "$APPDIR" "$OUT"
chmod +x "$OUT"

echo "==> Verificando o AppImage"
APPIMAGE_EXTRACT_AND_RUN=1 "$OUT" --version

PORT="$("$PY" - <<'PYCODE'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PYCODE
)"
export ANS_CONFIG_DIR="$ROOT/build/appimage/config" ANS_LOG_DIR="$ROOT/build/appimage/logs"
rm -rf "$ANS_CONFIG_DIR" "$ANS_LOG_DIR"
mkdir -p "$ANS_CONFIG_DIR" "$ANS_LOG_DIR"
APPIMAGE_EXTRACT_AND_RUN=1 "$OUT" --no-browser --no-tray --port "$PORT" > "$ROOT/build/appimage/server.log" 2>&1 &
PID=$!
cleanup() { kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true; }
trap cleanup EXIT
OK=0
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$PORT/api/public" > "$ROOT/build/appimage/public.json" 2>/dev/null; then OK=1; break; fi
  if ! kill -0 "$PID" 2>/dev/null; then break; fi
  sleep 0.5
done
if [ "$OK" != "1" ]; then
  echo "ERRO: servidor do AppImage não respondeu; log:" >&2
  cat "$ROOT/build/appimage/server.log" >&2 || true
  exit 1
fi
curl -fsS "http://127.0.0.1:$PORT/admin" | grep -q "Painel — Audio Network Stream"
curl -fsS -o "$ROOT/build/appimage/qr.svg" -w "qr.svg HTTP %{http_code} (%{size_download} bytes)\n" "http://127.0.0.1:$PORT/api/qr.svg"
echo "==> AppImage verificado com sucesso: $OUT ($(du -h "$OUT" | cut -f1))"
