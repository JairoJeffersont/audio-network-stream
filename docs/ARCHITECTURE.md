# Arquitetura

Este documento descreve como o Audio Network Stream é organizado, quais são os
fluxos de dados e de controle, e as decisões técnicas por trás deles.

## Visão geral

```text
┌──────────────────────────── computador transmissor ────────────────────────────┐
│                                                                                │
│  Fonte de áudio                         Servidor HTTP/WebSocket (Uvicorn)     │
│  ┌──────────────────────┐               ┌───────────────────────────────────┐  │
│  │ PulseProvider        │               │ GET  /, /admin, /client, /static  │  │
│  │  (pactl + parec)     │               │ GET  /api/public, /api/qr.svg     │  │
│  │ SoundDeviceProvider  │               │ POST /api/auth, /api/stream/*     │  │
│  │ WasapiLoopbackProvider│              │ PUT  /api/settings/*              │  │
│  │  (Windows)           │               │ WS   /ws/signal  (ouvintes)       │  │
│  └──────────┬───────────┘               │ WS   /ws/admin   (só loopback)    │  │
│             │ PCM s16le                 └───────────────┬───────────────────┘  │
│             ▼                                             │                      │
│  ┌──────────────────────┐   quadros     ┌────────────────▼──────────────────┐  │
│  │ AudioHub             │──────────────►│ StreamManager                     │  │
│  │  AudioConverter      │  Subscription │  ClientSession 1..N               │  │
│  │  VUMeter             │◄──────────────│  aiortc RTCPeerConnection         │  │
│  │  carry/pts           │  (fila curta  │  HubAudioTrack + OpusEncoder      │  │
│  └──────────────────────┘   por cliente)└────────────────┬──────────────────┘  │
│                                                           │ RTP/SRTP/UDP (ICE)  │
└───────────────────────────────────────────────────────────┼────────────────────┘
                                                            │
                              LAN (Wi-Fi/cabo, mesma sub-rede)
                                                            │
                                             ┌──────────────▼──────────────┐
                                             │ Navegador do ouvinte        │
                                             │  /client (PWA)              │
                                             │  RTCPeerConnection + <audio>│
                                             └─────────────────────────────┘
```

- **Controle** (páginas, API REST, sinalização e painel) trafega por HTTP e
  WebSocket na porta `8765` (configurável entre 1024 e 65535).
- **Mídia** trafega por WebRTC: RTP sobre SRTP/DTLS em UDP, usando ICE com
  candidatos locais. Não há STUN/TURN externo e não há streaming por HTTP.
- O servidor HTTP e o pipeline rodam no **mesmo loop asyncio**. A captura de
  áudio roda em threads/processos próprios e entrega PCM ao loop via
  `call_soon_threadsafe`.

## Módulos

| Módulo | Responsabilidade |
| --- | --- |
| `audio_network_stream.cli` | Argumentos de linha de comando, logs, bloqueio de instância única, inicialização da bandeja e do `AppController`. |
| `audio_network_stream.app` | `AppController`: monta configuração, pipeline, `StreamManager`, servidor Uvicorn (com socket pré-vinculado), watcher de rede, bandeja; coordena início, parada, reinício e encerramento. |
| `core.paths` | Resolve diretórios de configuração, logs e recursos web (funciona no código-fonte e com `sys.frozen` do PyInstaller; variáveis `ANS_CONFIG_DIR`, `ANS_LOG_DIR`, `ANS_WEB_DIR`). |
| `core.logging_setup` | Logs em arquivo rotativo (5 MiB × 3) em `logs/audio-network-stream.log` + console quando existe. |
| `core.security` | Hash de senha PBKDF2-HMAC-SHA256 (310 000 iterações, comparação em tempo constante), `TokenManager` (HMAC-SHA256 com expiração e rotação de segredo), sanitização de nome/User-Agent. |
| `core.instance_lock` | Trava de instância única (`instance.lock` na pasta de configuração). |
| `config.settings` | Modelos Pydantic (`Settings`, `ServerSettings`, `QualitySettings`, `SecuritySettings`…), perfis fixos e personalizado (`resolve_quality`), `ConfigStore` com escrita atômica e backup de arquivo corrompido. |
| `audio.base` | Interfaces abstratas `CaptureStream`, `DeviceProvider`, `DeviceInfo`. |
| `audio.pulse` | `PulseProvider`: lista fontes com `pactl -f json list sources` (fallback para texto), abre captura com `parec --format=s16le --rate=… --channels=… --device=…`; loopback = monitores (`*.monitor`). |
| `audio.portaudio` | `SoundDeviceProvider`: enumera dispositivos PortAudio (preferindo o hostapi do sistema: ALSA no Linux, WASAPI no Windows) e captura via callback do `sounddevice`. |
| `audio.windows_loopback` | `WasapiLoopbackProvider`: captura a saída do sistema no Windows com `PyAudioWPatch` (loopback WASAPI). |
| `audio.devices` | `DeviceManager`: agrega provedores, mantém a lista de dispositivos, estado de erros e `DeviceWatcher`. |
| `audio.resample` | `mix_channels` e `AudioConverter`: conversão de canais e reamostragem linear contínua (com estado entre blocos) para 48 kHz. |
| `audio.vu` | `compute_levels` e `VUMeter`: RMS/pico em dBFS por canal, `clipped`, `silent`, `active`. |
| `audio.pipeline` | `AudioHub` e `Subscription`: converte PCM em quadros do perfil, distribui para assinantes com fila limitada e descarte do quadro mais antigo, e calcula o VU. |
| `streaming.opus` | Patch do `aiortc.rtcrtpsender.get_encoder` que substitui o encoder Opus por `ConfigurableOpusEncoder`, configurável por sessão via `ContextVar`; `OpusSettings.from_profile`, `describe_profile`, `ensure_opus_sdp_channels` (anuncia/remove `stereo=1;sprop-stereo=1` no `fmtp` do Opus conforme os canais do perfil). |
| `streaming.track` | `HubAudioTrack`: fonte de mídia do aiortc; consome a `Subscription` do cliente e entrega quadros de áudio no ritmo do relógio. |
| `streaming.session` | `ClientSession`: negociação (offer/answer), candidatos, coleta de estatísticas reais (`collect_stats`), classificação de qualidade, fechamento idempotente com período de graça. |
| `streaming.manager` | `StreamManager`: início/parada da captura, renegociação ao trocar qualidade/fonte, aceitação de sinalização, limites, limpeza de sessões, eventos para o painel (`/ws/admin`), snapshot de estado. |
| `server.http` | Aplicação FastAPI: páginas, arquivos estáticos com CSP, API pública e administrativa, WebSockets, middlewares (limite de corpo, `Cache-Control: no-store`), `AuthRateLimiter`. |
| `network.interfaces` | Classificação e pontuação de interfaces (Ethernet/Wi-Fi privadas pontuam mais; loopback e CGNAT tratados), escolha manual/automática, `NetworkSnapshot` com URL, `NetworkWatcher`. |
| `tray.tray` | `TrayApplication` (pystray): ícone, menu, ações; falha de backend é registrada e o aplicativo segue sem bandeja. |

## Pipeline de áudio

1. **Captura**: o provedor escolhido entrega blocos PCM `s16le` na taxa e canais
   nativos do dispositivo (por exemplo 44,1 kHz mono, 48 kHz estéreo, 96 kHz).
   O bloco chega com um timestamp monotônico.
2. **`AudioHub.on_pcm(samples, sample_rate, channels)`**:
   - o `AudioConverter` faz mixagem para 1 ou 2 canais e reamostragem linear
     contínua para 48 kHz (mantém histórico entre blocos; não há cliques nas
     junções);
   - o `VUMeter` é atualizado **sempre** que há PCM, mesmo com a transmissão
     parada (pré-visualização para o painel);
   - se a transmissão está ativa e há assinantes, o PCM convertido é acumulado
     em `_carry` e cortado em quadros de `frame_samples` amostras (960 para
     20 ms, 480 para 10 ms, 1920 para 40 ms).
3. **Distribuição**: cada `Subscription` tem uma fila `deque` de tamanho
   `max(2, playback_buffer_ms // ptime_ms)` (no mínimo 2 quadros). Se a fila
   está cheia, o quadro mais antigo é descartado (`dropped`). O produtor nunca
   bloqueia e um cliente lento não afeta os outros. Sem assinantes ou com a
   transmissão parada, o carry é limpo (não acumula áudio antigo).
4. **Codificação**: `HubAudioTrack.recv()` lê o próximo quadro da assinatura e o
   entrega ao `RTCRtpSender` do aiortc. O patch de Opus usa um `ContextVar`
   para que cada sessão aplique seu próprio `OpusSettings` (bitrate, canais,
   `ptime`, FEC, modo e teto de REMB). O pacote RTP é montado em 48 kHz e o
   `pack` mantém o timestamp relativo ao primeiro quadro, compensando o atraso
   de priming do libopus (que pode gerar PTS negativo).
5. **Rede**: o aiortc cuida de ICE/DTLS/SRTP; o áudio sai em RTP sobre UDP.

Consequências projetadas:

- A taxa de saída é sempre 48 kHz; os perfis diferem em bitrate, canais e
  `ptime`.
- Quadros de perfis diferentes não coexistem em uma mesma sessão: trocar o
  perfil encerra as sessões com código `settings_changed` e o cliente reconecta
  com o novo perfil.
- Alterar a fonte, o dispositivo ou o buffer de reprodução também renegocia as
  sessões (o cliente recebe `settings_changed` e reconecta).
- O VU reflete o que está sendo capturado (não o que foi codificado).

## Sinalização WebRTC (`/ws/signal`)

O navegador é sempre quem oferece (`offer`); o transmissor responde
(`answer`). O WebSocket é usado apenas para controle; a mídia vai por UDP.

1. O cliente abre `ws://<host>:<porta>/ws/signal` (com `?token=…` se houver
   senha) e envia `{"type": "offer", "sdp": "..."}` em até 10 s. O `client.js`
   garante `stereo=1;sprop-stereo=1` no `fmtp` do Opus da oferta: o Chrome só
   habilita o decodificador Opus em estéreo quando esses parâmetros estão no
   próprio SDP local (sem eles, a faixa remota é entregue como mono). A resposta
   do transmissor também anuncia `stereo=1;sprop-stereo=1` para perfis de 2
   canais e omite/remove os parâmetros em perfis mono (`ensure_opus_sdp_channels`).
2. Validações: transmissão ativa (`stream_stopped`, WS 4004), limite de
   clientes (`limit_reached`, WS 4003), negociações pendentes (`busy`, WS 4029),
   tamanho/formato da oferta (`bad_offer`, WS 4400/4408).
3. O transmissor cria a `ClientSession`, define a resposta e envia:

   ```json
   {
     "type": "answer",
     "sdp": "v=0...",
     "session_id": "…",
     "config": {
       "station_name": "Audio Network Stream",
       "quality": { "profile": "balanced", "label": "Equilibrada", "bitrate_kbps": 64, "channels": 2, "ptime_ms": 20, "...": "..." },
       "playback_buffer_ms": 80,
       "streaming": true,
       "idle_timeout_s": 300,
       "server_version": "1.0.1"
     }
   }
   ```

4. Mensagens seguintes do cliente: `ice` (candidato), `state` (`playing`),
   `ping` → `pong`, `bye` (encerra sem tentar avisar de volta). O servidor envia
   `disconnected` antes de fechar o WebSocket quando precisa encerrar a sessão.
5. Após o encerramento do WebSocket, a sessão fecha e a assinatura é removida.
   Se a conexão WebRTC cair (`failed`/`disconnected`), o servidor tenta manter
   por um período de graça (10 s, configurável no controlador) antes de
   finalizar.

### Códigos de fechamento do WebSocket

| Código | Motivo (`code`) | Significado |
| --- | --- | --- |
| 1000 | `bye` / `connection_closed` | Cliente encerrou normalmente. |
| 1001 | `server_shutdown` | Transmissor encerrando. |
| 1008 | `bad_message` | Mensagens inválidas ou grandes demais após a negociação. |
| 1012 | `server_restart` | Servidor reiniciando (ex.: mudança de porta). |
| 4001 | `removed` | Ouvinte desconectado pelo painel. |
| 4003 | `limit_reached` | Limite de ouvintes simultâneos atingido. |
| 4004 | `stream_stopped` | Transmissão parada no momento da conexão. |
| 4008 | `idle_timeout` | Sinalização inativa por muito tempo. |
| 4010 | `settings_changed` | Qualidade, fonte ou buffer mudou; reconecte. |
| 4011 | `connection_failed` / `connection_lost` | Falha na conexão WebRTC. |
| 4029 | `busy` | Muitas negociações pendentes ao mesmo tempo. |
| 4400 / 4408 | `bad_offer` | Oferta inválida ou tempo esgotado aguardando a oferta. |
| 4401 | `auth_required` / `auth_changed` | Token ausente/inválido ou senha alterada. |
| 4403 | `forbidden` | `/ws/admin` acessado fora do loopback. |

O cliente web trata cada código: `settings_changed`, `connection_lost`,
`server_restart` e quedas de rede levam a reconexão automática (com backoff);
`removed` e `auth_changed` param e mostram mensagem com ação manual;
`limit_reached`, `stream_stopped` e `idle_timeout` mostram orientação.

## API administrativa e painel

- Todas as rotas `/api/*` (exceto `/api/public`, `/api/auth`,
  `/api/auth/check`) e `/ws/admin` exigem que o cliente esteja no loopback
  (`127.0.0.1`, `::1`). O middleware responde 403 para acessos da LAN.
- `/api/public` expõe apenas informações não sensíveis (nome da estação,
  versão, perfil atual, se há senha, limite de ouvintes).
- `/ws/admin` envia um `snapshot` inicial e depois eventos: `status`,
  `devices`, `clients`, `vu`, `network`, `settings`, `stream_state`.
- O painel (`web/admin/`) usa apenas JavaScript e CSS locais (sem frameworks
  de CDN). Toda atualização de DOM usa `textContent`/`style` via JS, compatível
  com a CSP `script-src 'self'; style-src 'self'`.

### Métricas reais

`ClientSession.collect_stats()` consulta `pc.getStats()` periodicamente
(`stats_interval`, padrão 2 s):

- **RTT**: do candidato indicado (`roundTripTime`/`currentRoundTripTime`).
- **Jitter**: do `inbound-rtp` remoto, quando disponível.
- **Perda**: derivada de `fractionLost`/`packetsLost` do relatório remoto.
- **Bitrate**: bytes enviados em nível IP (`outbound-rtp`), diferença entre
  coletas com janela mínima de 0,4 s e média móvel exponencial — por isso o
  valor fica acima do bitrate nominal do Opus (inclui cabeçalhos RTP/UDP/IP).
- **Qualidade**: `classify_quality(loss, rtt, jitter)` — `excellent`, `good`,
  `fair`, `poor` ou `unknown` quando ainda não há dados.

Nada é inventado: campos sem medição ficam `null`/`unknown` até existir uma
amostra real.

## Configuração e persistência

- Arquivo `config.json` na pasta de configuração do usuário:
  - Linux: `~/.config/audio-network-stream/config.json`;
  - Windows: `%APPDATA%\AudioNetworkStream\config.json`;
  - macOS: `~/Library/Application Support/AudioNetworkStream/config.json`.
- Escrita atômica (arquivo temporário + `os.replace`). Se o JSON estiver
  corrompido ou inválido, o arquivo original é preservado como
  `config.json.corrupt-<timestamp>` e os padrões são usados.
- `Settings.public_dict()` nunca inclui `password_hash`; envia
  `security.password_enabled`.
- `secret.key` (usado para assinar tokens de ouvintes) é gerado com 32 bytes
  aleatórios na primeira necessidade.

## Rede

`NetworkWatcher` atualiza periodicamente um `NetworkSnapshot`:

- Enumera interfaces ativas (excluindo loopback), obtém IPv4 e pontua cada uma
  (`score_interface`): Ethernet/Wi-Fi, IP privado RFC 1918, gateway padrão e
  interface com rota padrão somam pontos; CGNAT (`100.64.0.0/10`) recebe
  tratamento explícito (o Python 3.13 não a considera `is_private`).
- Se o usuário escolheu uma interface, ela é usada enquanto existir; caso
  contrário, usa a de maior pontuação.
- Quando o snapshot muda (troca de IP, interface ou porta), o painel recebe o
  evento `network` e o QR Code/URL são recalculados. O QR (`/api/qr.svg`) é um
  SVG gerado sob demanda a partir de `ctl.client_url`.

## Segurança em profundidade

- **Senha**: `PUT /api/settings/security` (rota administrativa, restrita ao
  loopback) aceita `new_password` (mínimo 4 caracteres) ou `remove_password`;
  a senha atual não é exigida porque o endpoint só é acessível no próprio
  computador.
- **Tokens**: `POST /api/auth` valida a senha com tempo constante e emite um
  token `base64(payload).hmac` com `exp` (TTL configurável de 1 a 168 h; padrão
  12 h). `AuthRateLimiter` limita tentativas por IP por minuto (padrão 8).
- **Troca/remoção de senha**: rotaciona o segredo e fecha todas as sessões
  existentes com `auth_changed` (WS 4401). Tokens antigos deixam de valer.
- **Limites**: corpo HTTP 128 KiB (413), JSON malformado (400), oferta 60 kB,
  mensagem de sinalização 16 KiB, até 10 mensagens inválidas antes de fechar
  com 1008, 8 negociações pendentes, máximo de clientes configurável (1–64).
- **CSP**: `default-src 'self'; script-src 'self'; style-src 'self'; img-src
  'self' data:; media-src 'self' blob:; connect-src 'self' ws: wss:; font-src
  'self'; worker-src 'self'; manifest-src 'self'; base-uri 'none';
  form-action 'self'; frame-ancestors 'none'`.
- **Cabeçalhos**: `X-Content-Type-Options: nosniff`, `Referrer-Policy:
  no-referrer`, `X-Frame-Options: DENY`, `Permissions-Policy` restritiva e
  `Cache-Control: no-store` em respostas dinâmicas/erros.

## Front-end

- `web/admin/index.html` + `web/static/js/admin.js`: painel de página única;
  conecta em `/ws/admin`, envia comandos por `fetch` para `/api/*`; renderiza
  tabela de ouvintes, VU (canvas/CSS), QR (imagem SVG), formulários de
  configuração. Tema persistido em `localStorage` (`theme.js`).
- `web/client/index.html` + `web/static/js/client.js`: cria
  `RTCPeerConnection({iceServers: []})`, envia oferta, recebe a resposta, anexa
  a faixa remota a um elemento `<audio>`, analisa o áudio com `AnalyserNode`
  para o VU local, coleta métricas com `pc.getStats()` a cada 2 s, reconecta
  com backoff exponencial (0,8 s × 1,7^n, teto de 8 s, com jitter) e trata todos os códigos de
  fechamento. Inclui Media Session, botão de instalação PWA, Wake Lock
  opcional e tela de senha.
- `web/sw.js`: cache versionado (`ans-shell-v1`) do shell do cliente; nunca
  guarda `/api/*`, `/ws/*` nem `/admin`. Navegação usa rede primeiro com
  fallback para o cache/`offline.html`.
- `web/manifest.json`: nome, ícones, `display: standalone`, tema e cor de
  fundo. Ícones gerados por `scripts/generate_icons.py`.

## Empacotamento

- **PyInstaller** (`packaging/audio_network_stream.spec`): modo pasta; inclui
  `web/` como dados, coleta `aiortc`, `av`, `pystray`, `qrcode`, submódulos de
  `uvicorn`, `websockets`, `pystray` e (no Windows) `pyaudiowpatch`. No Windows
  usa `console=False`, ícone e metadados de versão (`version_info.txt`).
  `core.paths.web_dir()` procura `web/` em `sys._MEIPASS` (PyInstaller), ao lado
  do executável e nos diretórios acima — por isso o mesmo código roda no
  repositório, no `.deb`, no AppImage e no Windows.
- **Linux**: `scripts/build_linux.sh` gera `dist/audio-network-stream/`.
  `packaging/linux/build_deb.sh` monta o `.deb` com `/opt/audio-network-stream`
  (binário + `_internal`), symlink em `/usr/bin`, `.desktop`, ícones hicolor
  64–512, unidade systemd de usuário e docs, e **verifica** o pacote extraindo
  e executando o servidor. `packaging/linux/build_appimage.sh` monta o AppDir e
  usa o `appimagetool` oficial (baixado na primeira execução) para gerar o
  AppImage, executando-o em seguida com `APPIMAGE_EXTRACT_AND_RUN=1`.
- **Windows**: `packaging/windows/build_windows.ps1` cria o venv, roda testes,
  chama o PyInstaller, gera o zip portátil e compila `installer.iss` com Inno
  Setup 6 (instalação por usuário, atalho no Menu Iniciar e opcional na área de
  trabalho).
- **CI/CD**: `.github/workflows/ci.yml` (lint + testes em Python 3.11/3.12/3.13
  e teste de navegador no Chrome do runner), `build-linux.yml` (DEB + AppImage)
  e `build-windows.yml` (executável + zip + instalador), com publicação de
  release em tags `v*`.

## Decisões e alternativas descartadas

| Decisão | Motivo |
| --- | --- |
| WebRTC (aiortc + navegador) em vez de streaming HTTP/MP3/OGG | Latência baixa com Opus, controle de congestionamento (REMB), jitter buffer do próprio navegador, sem plugins e com eco de funcionalidades de mídia (Media Session). |
| Um único loop asyncio | Evita corridas entre servidor e pipeline; a captura entrega dados por `call_soon_threadsafe` e o trabalho pesado de resample/encode fica em C (numpy/PyAV/libopus). |
| Fila curta por cliente com descarte do mais antigo | Isola ouvintes lentos; mantém a latência limitada em vez de acumular atraso. |
| Perfis fecham a sessão ao mudar | O encoder Opus é configurado na criação da sessão (inclui canais e `ptime`); renegociar em quente seria complexo e arriscado. |
| Sem STUN/TURN | Requisito de não depender de serviços externos e foco em LAN. |
| Painel restrito a loopback | Reduz a superfície de ataque; o administrador está sempre no próprio computador. O cliente é público na LAN. |
| Senha só para ouvintes | O painel já é inacessível pela LAN. |
| `config.json` + `secret.key` em pasta do usuário | Simples, inspecionável, sem banco de dados; escrita atômica e backup em corrupção. |
| PyInstaller em modo pasta (e não onefile) | Inicialização mais rápida, menos extração em cada execução e depuração mais simples; os pacotes .deb/AppImage/zip já são um único arquivo para distribuição. |
