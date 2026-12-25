#!/usr/bin/env bash
# Constrói o pacote .deb (amd64) a partir do build PyInstaller e verifica o
# pacote extraindo-o e executando o binário em uma porta livre.
#
# Uso: packaging/linux/build_deb.sh [--no-build]
#   --no-build  reaproveita dist/audio-network-stream se já existir
#
# Saída: dist/audio-network-stream_<versão>_<arch>.deb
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
ARCH="$(dpkg --print-architecture)"
BIN="$ROOT/dist/audio-network-stream/audio-network-stream"
APP_NAME="audio-network-stream"
PKG="${APP_NAME}_${VERSION}_${ARCH}"

if [ "$BUILD" = "1" ]; then
  "$ROOT/scripts/build_linux.sh"
elif [ ! -x "$BIN" ]; then
  echo "ERRO: $BIN não existe; rode sem --no-build." >&2
  exit 1
fi

STAGE="$ROOT/build/deb/$PKG"
OUT="$ROOT/dist/${PKG}.deb"
rm -rf "$STAGE"
mkdir -p "$STAGE/DEBIAN" \
  "$STAGE/opt/$APP_NAME" \
  "$STAGE/usr/bin" \
  "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/icons/hicolor/64x64/apps" \
  "$STAGE/usr/share/icons/hicolor/128x128/apps" \
  "$STAGE/usr/share/icons/hicolor/256x256/apps" \
  "$STAGE/usr/share/icons/hicolor/512x512/apps" \
  "$STAGE/usr/lib/systemd/user" \
  "$STAGE/usr/share/doc/$APP_NAME"

# Executável PyInstaller (binário + _internal/)
cp -a "$ROOT/dist/audio-network-stream/." "$STAGE/opt/$APP_NAME/"
ln -s "/opt/$APP_NAME/$APP_NAME" "$STAGE/usr/bin/$APP_NAME"

install -m 0644 "$LINUX_DIR/audio-network-stream.desktop" "$STAGE/usr/share/applications/audio-network-stream.desktop"
for size in 64 128 256 512; do
  install -m 0644 "$LINUX_DIR/audio-network-stream-${size}.png" \
    "$STAGE/usr/share/icons/hicolor/${size}x${size}/apps/audio-network-stream.png"
done
install -m 0644 "$LINUX_DIR/audio-network-stream.service" "$STAGE/usr/lib/systemd/user/audio-network-stream.service"
install -m 0644 "$LINUX_DIR/copyright" "$STAGE/usr/share/doc/$APP_NAME/copyright"
if [ -f "$ROOT/README.md" ]; then
  install -m 0644 "$ROOT/README.md" "$STAGE/usr/share/doc/$APP_NAME/README.md"
fi
if [ -f "$ROOT/CHANGELOG.md" ]; then
  install -m 0644 "$ROOT/CHANGELOG.md" "$STAGE/usr/share/doc/$APP_NAME/CHANGELOG.md"
fi

INSTALLED_SIZE="$(du -sk "$STAGE" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $APP_NAME
Version: $VERSION
Section: sound
Priority: optional
Architecture: $ARCH
Depends: libportaudio2, pulseaudio-utils, libc6
Recommends: xdg-utils
Installed-Size: $INSTALLED_SIZE
Maintainer: Audio Network Stream Contributors <noreply@example.com>
Homepage: https://github.com/SEU-USUARIO/audio-network-stream
Description: transmissor de áudio pela rede local com painel web e clientes WebRTC
 Audio Network Stream captura o áudio do computador (saída do sistema ou
 microfone) e o transmite em tempo real pela rede local (LAN). O painel
 administrativo fica em http://localhost:8765, com QR Code para os ouvintes
 abrirem a página do cliente no navegador (WebRTC/Opus, PWA instalável).
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/postrm"
chmod 0644 "$STAGE/DEBIAN/control"

echo "==> Empacotando $OUT"
dpkg-deb --build --root-owner-group "$STAGE" "$OUT"

echo "==> Metadados do pacote"
dpkg-deb --info "$OUT" | sed -n '1,22p'
dpkg-deb --contents "$OUT" | awk '{print $1, $6}' | grep -E "usr/bin|opt/audio-network-stream/audio-network-stream$|applications|systemd|doc/audio|icons/hicolor/256"

# ------------------------------------------------------------------ verificação real
VERIFY="$ROOT/build/deb/verify"
rm -rf "$VERIFY"
dpkg-deb -x "$OUT" "$VERIFY"
EXE="$VERIFY/opt/$APP_NAME/$APP_NAME"
echo "==> Verificação: $EXE --version"
"$EXE" --version

PORT="$("$PY" - <<'PYCODE'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PYCODE
)"
export ANS_CONFIG_DIR="$VERIFY/config" ANS_LOG_DIR="$VERIFY/logs"
mkdir -p "$ANS_CONFIG_DIR" "$ANS_LOG_DIR"
"$EXE" --no-browser --no-tray --port "$PORT" > "$VERIFY/server.log" 2>&1 &
PID=$!
cleanup() { kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true; }
trap cleanup EXIT
OK=0
for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:$PORT/api/public" > "$VERIFY/public.json" 2>/dev/null; then OK=1; break; fi
  if ! kill -0 "$PID" 2>/dev/null; then break; fi
  sleep 0.5
done
if [ "$OK" != "1" ]; then
  echo "ERRO: servidor do .deb não respondeu; log:" >&2
  cat "$VERIFY/server.log" >&2 || true
  exit 1
fi
curl -fsS "http://127.0.0.1:$PORT/admin" > "$VERIFY/admin.html"
grep -q "Painel — Audio Network Stream" "$VERIFY/admin.html"
curl -fsS "http://127.0.0.1:$PORT/client" > "$VERIFY/client.html"
curl -fsS -o "$VERIFY/qr.svg" -w "qr.svg HTTP %{http_code} (%{size_download} bytes)\n" "http://127.0.0.1:$PORT/api/qr.svg" || true
python3 - "$VERIFY" <<'PYCODE'
import json, sys
from pathlib import Path
verify = Path(sys.argv[1])
public = json.loads((verify / "public.json").read_text())
assert public["app"]["version"], public
assert "password_hash" not in json.dumps(public)
print("api/public OK:", public["app"]["name"], public["app"]["version"], "| station:", public["station_name"])
PYCODE
echo "==> .deb verificado com sucesso: $OUT ($(du -h "$OUT" | cut -f1))"
