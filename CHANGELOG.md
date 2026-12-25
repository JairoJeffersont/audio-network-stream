# Changelog

Todas as mudanças relevantes do Audio Network Stream são registradas neste arquivo.
O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e o
projeto usa [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [1.0.1] — 2026-12-25

### Corrigido

- **Reprodução estéreo nos clientes web**: em perfis de 2 canais, o Chrome
  entregava a faixa remota como mono (downmix) mesmo com o transmissor
  enviando Opus estéreo de verdade. O Chrome só habilita o decodificador Opus
  em estéreo quando o `fmtp` do Opus no próprio SDP local (a oferta) anuncia
  `stereo=1;sprop-stereo=1`; sem isso o áudio era misturado em mono.
  - `web/static/js/client.js` passou a incluir esses parâmetros na oferta SDP.
  - O transmissor agora garante o anúncio `stereo=1;sprop-stereo=1` na
    resposta SDP para perfis de 2 canais e o remove em perfis mono
    (`ensure_opus_sdp_channels` em `streaming/opus.py`).
  - O service worker foi versionado (`ans-shell-v2`) para atualizar o
    `client.js` em instalações PWA existentes.
- **Perfil mono continua mono**: em Econômica (ou Personalizada com 1 canal) a
  captura abre em 1 canal e o áudio chega com o mesmo sinal nos dois lados; o
  VU do cliente continua mostrando apenas **M**.
- **Testes de regressão**: teste WebRTC ponta a ponta com canais distintos
  (L=440 Hz, R=1 kHz) em `tests/test_e2e_webrtc.py`; teste unitário do ajuste
  de SDP em `tests/test_opus.py`; teste em Chrome real que começa em Econômica,
  troca para Equilibrada em execução e confirma `channelCount=2` e canais
  esquerdo/direito distintos em `tests/test_browser.py`.
- **Documentação**: nova seção “O áudio está em mono mesmo escolhendo perfil
  estéreo” em `docs/TROUBLESHOOTING.md` e nota sobre estéreo real no
  `docs/USER_GUIDE.md` e `docs/ARCHITECTURE.md`.

### Verificado em 2026-12-25 (Debian 13, Python 3.13.5)

- `ruff check src tests scripts packaging/entrypoint.py`: `All checks passed!`
- `pytest -m "not slow and not browser"`: **197 passed** em 30,55 s.
- `pytest -m browser`: **2 passed** em 22,44 s em Google Chrome 159 real
  (headless), incluindo a troca mono→estéreo com reconexão automática.
- `pytest -m slow`: **1 passed** em 41,32 s; saída do soak:
  `[soak] 40.2s | quadros recebidos=[2007, 2006] | RSS 116.8 -> 119.3 MB (delta +2.6 MB)`.
- Artefatos Linux 1.0.1 reconstruídos e verificados: `.deb` amd64 (59 MB) e
  AppImage x86_64 (78 MB), com `--version`, servidor HTTP, `/admin`, `/client`,
  `/api/public` e `/api/qr.svg` testados.
- Build Windows e workflows do GitHub Actions continuam não executados neste
  ambiente Linux.

## [1.0.0] — 2026-12-25

Primeira versão completa e verificada do produto.

### Adicionado

- **Transmissor desktop** (Python 3.11+) para Linux e Windows, com ícone e menu
  na bandeja do sistema (pystray) e fallback silencioso quando não há backend
  gráfico disponível.
- **Captura de áudio**:
  - Linux: fontes PulseAudio/PipeWire (`pactl`/`parec`) — monitores de saída
    (loopback do sistema) e entradas de microfone — com fallback para
    PortAudio (`sounddevice`).
  - Windows: WASAPI loopback (áudio do sistema) via `PyAudioWPatch` e entradas
    via `sounddevice`/PortAudio.
  - Detecção automática de dispositivos, atualização periódica e seleção de
    fonte pelo painel.
- **Pipeline de áudio em tempo real**: mixagem/reesample contínuo para 48 kHz,
  quadros de 10/20/40 ms, VU Meter estéreo (RMS/pico em dBFS, clipping) e fila
  curta por cliente com descarte do quadro mais antigo (um cliente lento não
  prejudica os demais).
- **WebRTC/Opus**: `aiortc` + `aiortc.codecs.opus` com encoder configurável por
  sessão (bitrate, canais, `ptime`, FEC, modo de aplicação e teto de REMB).
  Transporte real via DTLS-SRTP/UDP, ICE com candidatos locais (sem STUN/TURN
  externo). O cliente web usa `RTCPeerConnection` nativo do navegador.
- **Perfis de qualidade**: Econômica (32 kbps mono), Equilibrada (64 kbps
  estéreo, padrão), Alta qualidade (128 kbps estéreo) e Personalizada
  (16–256 kbps, mono/estéreo, 10/20/40 ms, FEC, buffer de 0–500 ms).
- **Painel administrativo web** em `http://localhost:8765/admin`, restrito a
  loopback, com tema claro/escuro, responsivo: estado da transmissão, VU Meter
  real, seleção de fonte, QR Code (`/api/qr.svg`), ouvintes conectados com
  métricas reais (RTT, jitter, perda, bitrate IP, estado, qualidade),
  desconexão individual, perfis, senha e limites.
- **Página do cliente** em `/client` (PWA instalável, service worker com cache
  do shell): reprodução por WebRTC, VU Meter local, métricas reais, pausa de
  transmissão, senha de acesso, reconexão automática, Media Session e Wake Lock
  opcional, mensagens de erro e tela de desconexão.
- **Segurança**: admin e API administrativa restritos a loopback; senha
  opcional com PBKDF2-HMAC-SHA256 (310 000 iterações); tokens HMAC com
  expiração e rotação de segredo; rate limit de tentativas e de conexões;
  CSP estrita; limite de corpo (128 KiB); limite de oferta SDP (60 kB) e de
  mensagens de sinalização; bloqueio de instância única; escrita atômica da
  configuração com backup de arquivo corrompido.
- **Rede**: escolha automática (por pontuação) ou manual da interface; URL de
  acesso/QR Code atualizados quando a rede muda; `http://<ip>:<porta>` exibe o
  painel para o próprio computador e o cliente para a rede local.
- **CLI**: `--version`, `--diagnostics`, `--no-browser`, `--no-tray`/`--headless`,
  `--port`, `--log-level`, `--open`.
- **Testes**: suíte pytest com testes unitários, de API/HTTP, de backend de
  áudio, de configuração/segurança, WebRTC ponta a ponta com `aiortc` real,
  teste de interface real (Playwright + Google Chrome) e soak de 40 s.
- **Empacotamento e distribuição**: build PyInstaller (Linux/Windows), pacote
  `.deb` (amd64) com desktop entry, ícones, serviço systemd de usuário e
  documentação; AppImage x86_64; instalador Windows em Inno Setup e zip
  portátil (scripts), workflows GitHub Actions de CI, build Linux e build
  Windows.
- **Documentação em português**: README, guia de instalação, guia do usuário,
  arquitetura, desenvolvimento, solução de problemas e limitações reais de
  reprodução em segundo plano.

### Verificado em 2026-12-25 (Debian 13, Python 3.13.5)

- `pytest -m "not slow and not browser"`: 195 testes aprovados.
- `pytest -m browser`: 1 teste aprovado em Google Chrome 159 real (headless).
- `pytest -m slow`: 1 teste aprovado (soak de 40 s com dois clientes WebRTC).
- `ruff check src tests`: sem avisos.
- `.deb` 1.0.0 amd64 (58 MB) e AppImage x86_64 (77 MB) construídos e
  verificados por extração/execução do binário e testes HTTP contra o servidor
  empacotado.
- Build Windows e workflows do GitHub Actions criados, mas **não executados**
  neste ambiente Linux — veja "Limitações" no README.

### Limitações conhecidas

- Sem STUN/TURN: projetado para a mesma rede local (LAN).
- Reprodução em segundo plano em celulares depende do navegador e do sistema
  operacional; não é garantida em todos os aparelhos.
- O instalador Windows e os workflows de CI não foram executados no ambiente
  de desenvolvimento (Linux); os artefatos Windows são produzidos pelo workflow
  `Build Windows` ou por `packaging/windows/build_windows.ps1` em uma máquina
  Windows.
