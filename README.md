# Audio Network Stream

Transmita o áudio deste computador (o som do sistema ou um microfone) pela rede
local e ouça em celulares, tablets e computadores pelo navegador — em tempo real,
com baixa latência, sem instalar aplicativo em cada aparelho e sem serviços
externos.

O transmissor é um aplicativo de bandeja do sistema para **Windows** e **Linux**
com um painel administrativo web em `http://localhost:8765/admin`. Os ouvintes
escaneiam o **QR Code**, abrem a página do cliente no navegador (PWA instalável)
e o áudio chega via **WebRTC/Opus**.

| Painel administrativo (tema escuro) | Cliente ouvindo |
| --- | --- |
| ![Painel administrativo](docs/screenshots/admin-com-cliente.png) | ![Cliente reproduzindo](docs/screenshots/client-playing.png) |

| Painel claro | Painel no celular | Cliente no celular |
| --- | --- | --- |
| ![Painel claro](docs/screenshots/admin-light.png) | ![Painel mobile](docs/screenshots/admin-mobile.png) | ![Cliente mobile](docs/screenshots/client-mobile.png) |

> Capturas reais feitas pelo teste de navegador (`pytest -m browser`) contra o
> servidor real com uma fonte de áudio de teste (senoide de 440 Hz).

## Funcionalidades

- **Transmissor para Windows e Linux** com ícone e menu na bandeja do sistema
  (abrir painel, iniciar/parar transmissão, reiniciar servidor, sair). O painel
  e o servidor continuam funcionando mesmo sem a janela do navegador aberta.
- **Seleção de fontes de áudio**:
  - saída do sistema (loopback) — PulseAudio/PipeWire no Linux e WASAPI no
    Windows;
  - microfones e outras entradas;
  - troca de fonte pelo painel, com atualização automática da lista.
- **VU Meter em tempo real** (RMS e pico em dBFS, por canal, indicador de
  clipping), tanto no painel quanto no cliente.
- **WebRTC/Opus de verdade**: sinalização por WebSocket, mídia por RTP/SRTP sobre
  UDP, ICE com candidatos locais. Sem HTTP streaming, sem plugins. A negociação
  SDP anuncia `stereo=1;sprop-stereo=1` no Opus (oferta e resposta) para que os
  navegadores recebam estéreo real, sem downmix mono.
- **Perfis de qualidade**:

  | Perfil | Opus | Canais | `ptime` | FEC | Modo | Buffer de reprodução |
  | --- | --- | --- | --- | --- | --- | --- |
  | Econômica | 32 kbps | mono | 20 ms | sim | `voip` | 100 ms |
  | Equilibrada (padrão) | 64 kbps | estéreo | 20 ms | sim | `audio` | 80 ms |
  | Alta qualidade | 128 kbps | estéreo | 20 ms | sim | `audio` | 100 ms |
  | Personalizada | 16–256 kbps | mono/estéreo | 10/20/40 ms | opcional | `lowdelay` (10 ms) ou `audio` | 0–500 ms |

- **Gestão de ouvintes**: lista com nome, navegador/sistema, IP, estado, tempo
  conectado, quadros enviados/descartados, métricas reais (RTT, jitter, perda de
  pacotes, bitrate em nível IP, qualidade) e botão de desconectar.
- **QR Code** apontando para a página do cliente, recalculado quando a rede ou
  a interface selecionada muda; seleção automática (por pontuação) ou manual da
  interface de rede.
- **Segurança**: painel restrito ao loopback; senha de acesso opcional para
  ouvintes (PBKDF2 + tokens HMAC com expiração); limite de conexões
  simultâneas; limite de tentativas de senha; CSP estrita; validação de todas
  as entradas; instância única.
- **Cliente PWA** com tema claro/escuro, instalação como aplicativo, cache do
  shell pelo service worker, reconexão automática, Media Session, Wake Lock
  opcional e avisos claros de erro.
- **Tratamento de erros e reconexão** no transmissor (captura cai → tenta de
  novo; rede muda → QR/URL atualizados; porta ocupada → mensagem clara) e no
  cliente (watchdog, backoff exponencial, retomada após pausa da transmissão).
- **Sem dependência de serviços externos**: nenhum STUN/TURN, CDN, fonte,
  telemetria ou analytics.

## Início rápido

### Linux (pacotes prontos)

Baixe o `.deb` ou o `.AppImage` da release (ou compile conforme
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)):

```bash
# Debian/Ubuntu (amd64)
sudo apt install ./audio-network-stream_1.0.1_amd64.deb
audio-network-stream
```

```bash
# AppImage (x86_64)
chmod +x AudioNetworkStream-1.0.1-x86_64.AppImage
./AudioNetworkStream-1.0.1-x86_64.AppImage
# sem FUSE: ./AudioNetworkStream-1.0.1-x86_64.AppImage --appimage-extract-and-run
```

O painel abre em `http://localhost:8765/admin`. O pacote `.deb` depende de
`libportaudio2` e `pulseaudio-utils` (`pactl`/`parec`). Os artefatos gerados
neste ambiente foram construídos em Debian 13 e exigem glibc ≥ 2.39 (Debian 13
e Ubuntu 24.04+); o workflow de build compila em `ubuntu-22.04` para gerar
artefatos com requisito menor. O sistema recomendado é Debian/Ubuntu com
PipeWire (via `pipewire-pulse`) ou PulseAudio.

### Windows

Use o instalador `AudioNetworkStream-Setup-1.0.1-x64.exe` (por usuário, não
exige administrador) ou o zip portátil `AudioNetworkStream-1.0.1-portable-x64.zip`
gerados pelo workflow **Build Windows** ou por
`packaging\windows\build_windows.ps1` em uma máquina Windows. Ao abrir, o
aplicativo fica na bandeja do sistema e o painel abre em
`http://localhost:8765/admin`.

> **Importante**: o código, os scripts e o instalador Windows foram escritos,
> mas **não foram executados** no ambiente de desenvolvimento (Debian 13). Veja
> [Limitações e o que foi realmente verificado](#limitações-e-o-que-foi-realmente-verificado).

### A partir do código-fonte

Requer Python 3.11+ (desenvolvido e testado com 3.13.5).

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"      # ou: pip install -e .
.venv/bin/audio-network-stream          # no Windows: .venv\Scripts\audio-network-stream.exe
```

No Linux, instale antes as bibliotecas de sistema:

```bash
# Debian/Ubuntu
sudo apt install libportaudio2 pulseaudio-utils
```

Uso: abra o painel em `http://localhost:8765/admin`, escolha a fonte de áudio,
clique em **Iniciar transmissão**, aponte o celular para o QR Code (mesma rede
Wi-Fi/cabeada do computador) e toque em **Ouvir**.

Opções de linha de comando: `audio-network-stream --help` (`--no-browser`,
`--no-tray`/`--headless`, `--port`, `--log-level`, `--open`, `--diagnostics`,
`--version`).

## Como funciona

```text
Fonte de áudio (PulseAudio/PipeWire, WASAPI loopback, microfone)
        │  PCM s16le (qualquer taxa/canais)
        ▼
AudioHub ──► AudioConverter (mix + resample p/ 48 kHz) ──► VU Meter
        └──► quadros PCM do perfil (10/20/40 ms)
                 └──► Subscription por cliente (fila curta, descarte do mais antigo)
                          └──► HubAudioTrack (aiortc) ──► Opus configurável
                                   └──► RTP/SRTP/UDP ──► navegador (WebRTC)
```

- **Sinalização**: `/ws/signal` (WebSocket). O navegador envia uma oferta SDP,
  o transmissor responde com a resposta e candidatos ICE. Mensagens de estado,
  ping/pong e `bye` também passam por ali.
- **Administração**: HTTP em `/api/*` + WebSocket `/ws/admin` (somente
  loopback), com eventos de estado, VU, ouvintes, configurações e rede em tempo
  real.
- **Mídia**: o áudio nunca passa por HTTP — sai codificado em Opus dentro de
  RTP/SRTP sobre UDP, com ICE usando os endereços locais das duas pontas.
  Por isso não há STUN/TURN e o produto é destinado à mesma rede local.

Detalhes completos em [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Segurança

- O painel (`/admin`), a API administrativa (`/api/*`) e `/ws/admin` só aceitam
  conexões originadas do próprio computador (loopback). Acessos pela rede local
  recebem 403 / fechamento 4403.
- A senha de acesso aos ouvintes é opcional e armazenada apenas como hash
  PBKDF2-HMAC-SHA256 (310 000 iterações, salt aleatório). O hash nunca é
  enviado ao navegador.
- Com senha ativa, `/ws/signal` exige um token HMAC-SHA256 obtido em
  `/api/auth` (com rate limit por IP). Trocar ou remover a senha encerra as
  sessões existentes (código `auth_changed`).
- Limites: oferta SDP até 60 kB, mensagens de sinalização até 16 KiB, até 8
  negociações pendentes, corpo HTTP até 128 KiB, até 64 clientes simultâneos
  (padrão 16), timeout de inatividade (padrão 5 min).
- CSP restritiva em todas as páginas; sem scripts inline, sem CDNs.
- WebRTC usa DTLS-SRTP obrigatório; a sinalização fica na mesma porta HTTP
  (use uma rede local confiável; não exponha a porta à internet).

## Testes e builds (resultados reais)

Ambiente de verificação: **Debian 13 (trixie) x86_64, Python 3.13.5, Google
Chrome 159.0.8154.112 headless, PipeWire 1.4.2**.

| Verificação | Comando | Resultado real |
| --- | --- | --- |
| Lint | `.venv/bin/ruff check src tests scripts packaging/entrypoint.py` | `All checks passed!` |
| Unitários, API, áudio, segurança, WebRTC E2E | `pytest -m "not slow and not browser"` | **197 passed** (30,6 s; inclui 14 testes WebRTC ponta a ponta com `aiortc` real, incluindo estéreo L≠R) |
| Interface real no navegador | `pytest -m browser` | **2 passed** (22,4 s; Playwright + Chrome real: admin e cliente, VU, métricas, pausa, desconexão, senha e troca mono→estéreo com canais distintos) |
| Estabilidade (soak) | `pytest -m slow` | **1 passed** (40 s, 2 clientes WebRTC: 2007/2006 quadros recebidos por cliente, RSS +2,6 MB) |
| Pacote `.deb` | `packaging/linux/build_deb.sh` | **construído e verificado** (`dist/audio-network-stream_1.0.1_amd64.deb`, 59 MB; extraído com `dpkg-deb -x`, `--version` e servidor HTTP testados) |
| AppImage | `packaging/linux/build_appimage.sh` | **construído e verificado** (`dist/AudioNetworkStream-1.0.1-x86_64.AppImage`, 78 MB; executado com `APPIMAGE_EXTRACT_AND_RUN=1`, `--version` e servidor HTTP testados) |
| Executável PyInstaller | `scripts/build_linux.sh` | **construído** em `dist/audio-network-stream/` (228 MB descompactado); cliente WebRTC real conectado ao binário empacotado recebeu quadros |
| Instalador Windows / workflow Windows | — | **não executado neste ambiente Linux** (arquivos criados; rode em Windows ou via GitHub Actions) |
| Workflows GitHub Actions | — | **criados, não executados** (o repositório local não tem remoto) |

Os testes de navegador e soak não rodam por padrão (`pytest` sem marcadores
roda 197 testes rápidos). O teste de navegador exige Google Chrome e Playwright.
Os números podem variar levemente entre execuções e máquinas.

### Limitações e o que foi realmente verificado

- **Windows não foi testado em execução.** A captura WASAPI loopback
  (`PyAudioWPatch`), os caminhos de arquivo e a bandeja usam código específico
  de Windows que foi escrito e coberto por testes com dublês, mas não foi
  executado em uma máquina Windows neste ambiente. O mesmo vale para o
  instalador Inno Setup e o workflow `Build Windows`.
- **AppImage** foi executado com extração (`APPIMAGE_EXTRACT_AND_RUN=1`) porque
  o ambiente não tem FUSE; o uso normal depende de FUSE ou do pacote
  `libfuse2`/`libfuse3`.
- **Celulares físicos não foram testados.** O teste de navegador usa Chrome
  desktop headless em `127.0.0.1`. A página do cliente foi validada por HTTP a
  partir do IP da LAN (inclusive sinalização WebRTC) nos testes E2E, mas
  navegadores móveis reais (iOS/Android) não foram exercitados.
- **Reprodução em segundo plano** depende do navegador e do sistema
  operacional. Veja [`docs/BACKGROUND_PLAYBACK.md`](docs/BACKGROUND_PLAYBACK.md)
  para o que é garantido e o que não é.
- **Rede local apenas**: sem STUN/TURN, não funciona entre redes diferentes
  (NAT/internet).
- **Captura real** no Linux usa `parec`/`pactl`; no ambiente de testes com
  áudio, a captura foi exercitada também com o servidor empacotado sobre
  PipeWire (fonte real detectada e quadros entregues a um cliente WebRTC).
  Os testes automatizados usam provedores de captura simulados com senoide
  conhecida para medir níveis e frequência com precisão.

## Estrutura do projeto

```text
audio-network-stream/
├── src/audio_network_stream/
│   ├── app.py                # AppController: ciclo de vida, servidor, rede, tray
│   ├── cli.py                # CLI e ponto de entrada
│   ├── audio/                # captura (Pulse/PipeWire, PortAudio, WASAPI loopback),
│   │                         # pipeline, resample, VU Meter, dispositivos
│   ├── config/               # Settings (Pydantic), perfis, ConfigStore atômico
│   ├── core/                 # caminhos, logs, segurança (PBKDF2/HMAC), instância única
│   ├── network/              # detecção/pontuação de interfaces e snapshot de rede
│   ├── server/               # FastAPI: páginas, API administrativa, /ws/signal, /ws/admin
│   ├── streaming/            # StreamManager, ClientSession, HubAudioTrack, patch Opus
│   └── tray/                 # bandeja do sistema (pystray)
├── web/                      # painel (admin/), cliente PWA (client/), CSS/JS/ícones, sw.js
├── tests/                    # pytest: unitários, API, áudio, WebRTC E2E, browser, soak
├── packaging/
│   ├── audio_network_stream.spec   # PyInstaller (Linux e Windows)
│   ├── entrypoint.py
│   ├── linux/                # desktop, ícones, service, copyright, build_deb.sh, build_appimage.sh
│   └── windows/              # build_windows.ps1, installer.iss, version_info.txt, app.ico
├── scripts/                  # build_linux.sh, generate_icons.py
├── docs/                     # documentação pt-BR e capturas de tela reais
├── .github/workflows/        # ci.yml, build-linux.yml, build-windows.yml
├── pyproject.toml, requirements.txt, requirements-dev.txt
├── README.md, CHANGELOG.md, LICENSE, .gitignore
```

## Documentação

- [`docs/INSTALLATION.md`](docs/INSTALLATION.md) — instalação, firewall,
  inicialização automática, desinstalação.
- [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) — guia do painel, fontes, perfis,
  QR Code, ouvintes, senha, métricas.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — arquitetura, pipeline,
  protocolo de sinalização, códigos de fechamento e decisões técnicas.
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) — ambiente de desenvolvimento,
  testes, builds, releases e contribuição.
- [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) — solução de problemas.
- [`docs/BACKGROUND_PLAYBACK.md`](docs/BACKGROUND_PLAYBACK.md) — limitações
  reais de reprodução em segundo plano por navegador e dispositivo.
- [`CHANGELOG.md`](CHANGELOG.md) — histórico de versões.

## Licença

MIT — veja [`LICENSE`](LICENSE).
