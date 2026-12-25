# Desenvolvimento

Este documento cobre ambiente de desenvolvimento, testes, builds, releases e
convenções do projeto.

## Requisitos

- **Python 3.11+** (o ambiente de referência usa 3.13.5; o código evita
  recursos exclusivos de versões mais novas).
- **Linux**: `libportaudio2`, `pulseaudio-utils`, `libgl1`/`libegl1` (para
  Pillow/imagens), `dpkg`/`fakeroot` (para o `.deb`), `curl` e `wget` (builds).
- **Teste de navegador**: Google Chrome instalado e o pacote Python
  `playwright` (não é necessário `playwright install`: o teste usa o Chrome do
  sistema).
- **Instalador Windows**: Windows 10/11 x64, Python 3.11+, Inno Setup 6.
- Não há dependência de Node.js, bundler ou framework front-end.

## Ambiente de desenvolvimento

```bash
cd audio-network-stream
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/audio-network-stream            # ou: .venv/bin/python -m audio_network_stream
```

Variáveis de ambiente úteis (também usadas em testes):

| Variável | Efeito |
| --- | --- |
| `ANS_CONFIG_DIR` | Pasta alternativa para `config.json`, `secret.key`, `instance.lock`. |
| `ANS_LOG_DIR` | Pasta alternativa para os logs. |
| `ANS_WEB_DIR` | Pasta alternativa com os arquivos de `web/`. |
| `ANS_NO_CONSOLE=1` | Desliga o handler de console dos logs. |

No código-fonte, `audio-network-stream --no-browser --no-tray --port 8899
--log-level DEBUG` é útil para desenvolvimento. `--diagnostics` mostra os
caminhos resolvidos.

Regenerar ícones (PWA, favicon, bandeja e `packaging/windows/app.ico`,
`packaging/linux/audio-network-stream-*.png`):

```bash
.venv/bin/python scripts/generate_icons.py
```

> `scripts/generate_icons.py` regenera os ícones de `web/static/icons/`; os
> arquivos de `packaging/` foram gerados com `draw_icon` do mesmo módulo.

## Qualidade de código

```bash
.venv/bin/ruff check src tests scripts packaging/entrypoint.py
.venv/bin/ruff check src tests scripts packaging/entrypoint.py --fix
```

Configuração no `pyproject.toml`: `line-length = 100`, regras `E, F, W, I, B,
UP` (com `E501` e `B008` ignoradas — FastAPI usa `Depends()` em defaults).
`src`, `tests`, `scripts` e `packaging/entrypoint.py` são verificados.

Convenções gerais:

- Código, nomes e comentários em português ou inglês técnico; mensagens de UI e
  erros voltados ao usuário em português.
- Sem dependências novas de front-end (CSP `script-src 'self'`; nada de scripts
  inline ou `<style>` inline; JS pode definir `el.style.*`).
- Toda rota administrativa nova deve ficar no router `admin` (que já exige
  loopback) e nunca expor `password_hash`/segredos.
- Qualquer mudança no shell do cliente (HTML/CSS/JS em cache) exige atualizar
  `CACHE_NAME` em `web/sw.js` (hoje `ans-shell-v1`).
- Erros de captura/rede nunca devem derrubar o servidor: registrar no log e
  refletir no estado/eventos do painel.

## Testes

```bash
# suíte rápida (padrão): unitários, API, áudio, WebRTC E2E — sem navegador/soak
.venv/bin/pytest -m "not slow and not browser" -q

# interface real no Chrome (grava capturas em docs/screenshots/)
.venv/bin/pytest -m browser -q

# soak de 40 s com dois clientes WebRTC reais
.venv/bin/pytest -m slow -q -s
```

Configuração: `pytest` com `asyncio_mode = "auto"` (pytest-asyncio), marcadores
`slow` e `browser`. O `conftest.py` fornece:

- `FakeCapture`/`FakeProvider`: provedores de captura simulados que geram uma
  senoide contínua de **440 Hz, amplitude 0,5** em PCM `s16le` (RMS esperado
  ≈ −9,03 dBFS, pico ≈ −6,02 dBFS), com opções para simular falha de abertura e
  falha após N blocos.
- `make_controller`/`running`: sobem o `AppController` completo (FastAPI +
  Uvicorn + aiortc) em uma porta efêmera com pastas temporárias, intervalos
  curtos de VU/estatísticas e provedores falsos.
- `LoopbackClient`: cliente **WebRTC real** (websockets + `aiortc.RTCPeerConnection`)
  que abre `/ws/signal`, envia oferta, recebe resposta, coleta quadros Opus
  decodificados, analisa frequência/níveis e captura o código de fechamento do
  WebSocket.

### Mapa dos testes (200 coletados)

| Arquivo | Testes | Cobertura |
| --- | --- | --- |
| `tests/test_config_security.py` | 39 | Defaults e validações de `Settings`, `public_dict` sem hash, `ConfigStore` (roundtrip, corrupção com backup, schema), perfis fixos e personalizado, `describe_profile`, PBKDF2, tokens (expiração, rotação, segredo fraco), sanitização/UA/identidade, `classify_quality`, `InstanceLock`. |
| `tests/test_audio_pipeline.py` | 28 | VU Meter (senoide, silêncio, clipping, mono, canais independentes), mixagem, `AudioConverter` (44,1 kHz→48 kHz contínuo, 96 kHz mono→48 kHz estéreo, lookahead, reset), `AudioHub` (VU sem transmissão, tamanhos de quadro por perfil, conversão, isolamento entre assinantes com descarte do mais antigo, parada/retomada, `Subscription.close`, chamada de thread externa). |
| `tests/test_opus.py` | 12 | Patch de Opus idempotente/contexto, encode por perfil e personalizado (10/40 ms), validações, teto/piso/variação de REMB, reset, `pack` com timestamp relativo, ajuste de `stereo=1;sprop-stereo=1` no SDP (estéreo/mono, `fmtp` ausente/presente, preservação de outros parâmetros). |
| `tests/test_audio_backends.py` | 56 | Parsing de `pactl`, `PulseProvider` (JSON, fallback texto, erros, disponibilidade, captura com `parec` falso), `SoundDeviceProvider` (hostapi preferido, fallback, ordenação), WASAPI loopback fake, `DeviceManager`/`DeviceWatcher`, `default_providers` por plataforma, detecção/pontuação de interfaces, rota padrão, `NetworkWatcher`. |
| `tests/test_cli_misc.py` | 26 | Parser CLI, `--version`, `--diagnostics`, resolução de caminhos (Linux/Windows/macOS, frozen, `ANS_*`), logging, ícone da bandeja, `TrayApplication` com pystray falso, ciclo de vida do `AppController`, retomada da transmissão, falha/recuperação de captura, abertura de porta falhando/recuperando, porta ocupada, abertura de navegador, atualização de rede. |
| `tests/test_http_api.py` | 22 | Restrição a loopback, `AuthRateLimiter`, páginas/estáticos/CSP/cabeçalhos, bloqueio da LAN no admin/API/`/ws/admin`, `/api/public`, status inicial, start/stop e VU com níveis reais, seleção de dispositivo, refresh/QR, QR 404 sem rede, perfis/personalizado/validações/persistência, reabertura de captura ao trocar qualidade, áudio/dispositivo, rede, servidor (porta/nome), senha (login/check/remoção/troca/TTL), rate limit, validações, disconnect 404, corpo >128 KiB → 413 com `no-store`, JSON malformado, restart. |
| `tests/test_e2e_webrtc.py` | 14 | WebRTC real ponta a ponta: áudio Opus/tom 440 Hz + métricas reais (RTT, jitter, perda, bitrate IP) + VU/eventos do painel; 3 perfis fixos aplicados à sessão (incluindo anúncio `stereo=1` no SDP); estéreo real com canais distintos L=440 Hz/R=1 kHz; 3 clientes independentes; pausa/retomada da transmissão sem derrubar ouvintes; desconexão individual (4001) sem afetar os outros; troca de qualidade fecha com 4010 e novo perfil vale para a próxima sessão; limite de clientes (4003) e reuso de vaga; `busy` (4029); ofertas inválidas (4400) e transmissão parada (4004); senha protege `/ws/signal` (4401), troca de senha fecha sessão (4401) e invalida token antigo, remoção libera; `/ws/admin` snapshot/eventos/VU/clients em tempo real e bloqueio 4403 pela LAN; cliente LAN real. |
| `tests/test_browser.py` | 2 | Playwright + Google Chrome headless contra o servidor real: (1) painel (estado, VU real, tema claro/escuro, mobile sem rolagem horizontal), cliente (clique em Ouvir, WebRTC real, `<audio>` com faixa `live` não pausada/mutada, VU local, métricas reais, timer), pausa/retomada, desconexão individual e tela de removido, tentar novamente, senha (errada/correta), remoção de senha sem derrubar cliente, ausência de erros inesperados no console, capturas em `docs/screenshots/`; (2) troca mono→estéreo em execução com canais distintos no Chrome (`channelCount=2`, L≈440 Hz, R≈1 kHz). |
| `tests/test_soak.py` | 1 | 40 s com 2 clientes WebRTC reais: sem quedas, quadros recebidos por cliente, `frames_delivered`, filas/descartes, métricas presentes ao final, tom 440 Hz ainda correto, ping/pong, crescimento de RSS limitado. |

### Resultados reais da última execução (2026-12-25)

Ambiente: Debian 13 x86_64, 4 vCPU, 7,5 GiB RAM, Python 3.13.5, Google Chrome
159.0.8154.112 headless, PipeWire 1.4.2.

- `ruff check src tests scripts packaging/entrypoint.py`: `All checks passed!`
- `pytest -m "not slow and not browser" -q`: **197 passed** em 30,55 s
  (os 3 testes `slow`/`browser` ficam desmarcados).
- `pytest -m browser -q`: **2 passed** em 22,44 s.
- `pytest -m slow -q -s`: **1 passed** em 41,32 s; saída do soak:
  `[soak] 40.2s | quadros recebidos=[2007, 2006] | RSS 116.8 -> 119.3 MB (delta +2.6 MB)`.
- Smoke com o servidor empacotado (PyInstaller/`.deb`/AppImage): captura real
  via PipeWire detectada, cliente WebRTC recebeu quadros; em uma medição do
  perfil Equilibrada: RTT 1,74 ms, jitter 0,46 ms, perda 0,0%, bitrate 80,2 kbps.

Os testes de E2E, navegador e soak usam captura simulada (senoide determinística)
para que os números sejam reproduzíveis sem hardware de áudio; o caminho real
de captura (`parec`/PulseAudio/PipeWire) é exercitado pelo smoke manual com o
servidor empacotado.

### Depurando testes

- Falhas de porta: os testes usam `free_port` (porta efêmera); conflitos são
  raros, mas rode isolado (`pytest tests/test_e2e_webrtc.py::nome -q -s`).
- `LoopbackClient` imprime mensagens recebidas em `client.messages`; o helper
  `wait_type` aguarda mensagens do WebSocket de sinalização.
- No teste de navegador, erros de console viram falha com a lista
  `console_problems`; screenshots são gravados em `docs/screenshots/`.
- `Uvicorn` usa `ws="websockets-sansio"` (requer uvicorn >= 0.35; os
  requirements pedem uvicorn >= 0.35). Se atualizar dependências, rode os testes
  de `/ws/signal` e `/ws/admin` novamente.

## Builds

### Linux (PyInstaller + .deb + AppImage)

```bash
scripts/build_linux.sh                    # dist/audio-network-stream/ (pasta)
packaging/linux/build_deb.sh              # refaz o build e gera dist/*.deb
packaging/linux/build_deb.sh --no-build   # reaproveita dist/audio-network-stream
packaging/linux/build_appimage.sh         # baixa appimagetool na 1ª vez
```

- `packaging/audio_network_stream.spec` é compartilhado entre Linux e Windows:
  coleta `web/` como dados, `aiortc`, `av`, `pystray`, `qrcode` e submódulos de
  `uvicorn`/`websockets`; no Windows usa `console=False`, `app.ico` e
  `version_info.txt`.
- O `.deb` é montado em `build/deb/` com `dpkg-deb --build --root-owner-group`
  e verificado pelo próprio script (extrai com `dpkg-deb -x`, executa
  `--version` e sobe o servidor para conferir `/admin`, `/client`, `/api/public`
  e `/api/qr.svg`).
- O AppImage é montado em `build/appimage/` e verificado com
  `APPIMAGE_EXTRACT_AND_RUN=1` (o ambiente de build não tem FUSE).
- Tamanhos de referência (1.0.1): pasta PyInstaller 228 MB; `.deb` 59 MB;
  AppImage 78 MB.

### Windows

```powershell
# Em Windows 10/11 x64, com Python 3.11+ e Inno Setup 6 (para o instalador)
powershell -ExecutionPolicy Bypass -File packaging\windows\build_windows.ps1
# opções: -SkipTests, -SkipInstaller, -RecreateVenv
```

Gera `dist\AudioNetworkStream\AudioNetworkStream.exe` (portátil),
`dist\windows\AudioNetworkStream-<versão>-portable-x64.zip` e
`dist\windows\AudioNetworkStream-Setup-<versão>-x64.exe`.

**Não foi executado no ambiente Linux de desenvolvimento**; use o workflow
`Build Windows` ou uma máquina Windows para gerar/validar.

### GitHub Actions

- `.github/workflows/ci.yml`: lint + `pytest -m "not slow and not browser"` em
  Python 3.11, 3.12 e 3.13; teste `browser` no Python 3.13 se o runner tiver
  Chrome.
- `.github/workflows/build-linux.yml`: em `workflow_dispatch` e tags `v*`,
  roda lint/testes, gera `.deb` e AppImage em `ubuntu-22.04` e publica em uma
  GitHub Release quando for tag.
- `.github/workflows/build-windows.yml`: em `workflow_dispatch` e tags `v*`,
  instala Inno Setup, executa `packaging\windows\build_windows.ps1 -SkipTests`
  (após rodar lint/testes), publica artefatos e release em tags.

Os workflows foram escritos e revisados, mas não puderam ser executados neste
ambiente (repositório local sem remoto no GitHub). Ao publicar, rode
`workflow_dispatch` uma vez para validar antes de criar a tag.

## Processo de release

1. Atualize a versão em `src/audio_network_stream/__init__.py`
   (`__version__`), `pyproject.toml` e `packaging/windows/version_info.txt`
   (e `packaging/linux/audio-network-stream.service`/`.desktop` se necessário).
2. Atualize `CHANGELOG.md`.
3. Rode `ruff`, a suíte rápida, o teste de navegador e o soak.
4. (Opcional, local) Gere e teste `.deb` e AppImage; em Windows, gere o
   instalador.
5. Troque os placeholders `SEU-USUARIO` em `pyproject.toml`,
   `packaging/windows/installer.iss`, `packaging/linux/copyright` e
   `packaging/linux/audio-network-stream.service` pelo usuário/organização real
   do repositório.
6. Crie a tag `vX.Y.Z` e faça push: os workflows `Build Linux` e `Build Windows`
   publicam os artefatos na GitHub Release.

## Estrutura de pastas

Veja a árvore no [`README.md`](../README.md#estrutura-do-projeto). Pontos de
atenção ao contribuir:

- `src/audio_network_stream/streaming/opus.py` depende de detalhes internos do
  aiortc (`aiortc.rtcrtpsender.get_encoder`) — há testes específicos em
  `tests/test_opus.py`; valide após atualizar `aiortc`/`av`.
- O resample em `audio/resample.py` mantém estado entre blocos e tem lookahead
  de 1 amostra; os testes de continuidade em `tests/test_audio_pipeline.py`
  cobrem o caso de borda.
- `server/http.py` centraliza CSP, limite de corpo e cabeçalhos; alterações no
  HTML/JS devem continuar compatíveis com `script-src 'self'; style-src 'self'`.
- Testes que usam tempo real (E2E/WebRTC) toleram variação de máquina; evite
  asserções de tempo excessivamente apertadas.
