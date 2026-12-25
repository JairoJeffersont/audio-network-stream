# Instalação

O Audio Network Stream tem duas partes:

- **Transmissor** — aplicativo desktop para o computador que envia o áudio
  (Windows 10/11 x64 ou Linux x86_64). É o único componente que precisa ser
  instalado.
- **Ouvintes** — qualquer celular, tablet ou computador na mesma rede local com
  um navegador moderno (Chrome, Edge, Firefox, Safari recente). Nada precisa
  ser instalado neles; o cliente é uma página web (PWA instalável).

## Requisitos

### Sistema operacional

- **Linux**: x86_64. Os pacotes `.deb`/AppImage gerados localmente foram
  construídos e testados em **Debian 13 (trixie, glibc 2.41)** e exigem
  **glibc ≥ 2.39** (maior versão de símbolo `GLIBC_*` encontrada nos binários
  empacotados) — na prática, Debian 13 e Ubuntu 24.04 ou mais novos. Eles não
  foram testados em outras distribuições/versões. O workflow `Build Linux`
  compila em `ubuntu-22.04`, gerando artefatos com requisito de glibc menor
  (não executado neste ambiente). Requer `libportaudio2` e `pulseaudio-utils`
  (`pactl` e `parec`). Funciona com PulseAudio ou PipeWire (via
  `pipewire-pulse`), que é o padrão em desktops modernos.
- **Windows**: 10 ou 11, 64 bits. O áudio do sistema é capturado por WASAPI
  loopback (`PyAudioWPatch`); microfones usam PortAudio (`sounddevice`).
  **Atenção**: o build Windows não foi executado no ambiente de desenvolvimento
  Linux (veja o README); trate-o como beta até validar na sua máquina.
- **macOS**: não é um alvo suportado oficialmente nesta versão (o código de
  caminhos existe, mas captura e empacotamento não foram implementados/testados
  para macOS).

### Navegadores dos ouvintes

- Chrome/Chromium, Edge, Firefox e Safari em versões atuais (WebRTC + Opus).
- O cliente exige uma conexão com a mesma rede local do transmissor e suporte a
  `RTCPeerConnection` (todos os navegadores atuais têm).
- Recursos opcionais dependem do navegador: instalação como PWA, Media Session,
  Screen Wake Lock e reprodução em segundo plano (veja
  [`BACKGROUND_PLAYBACK.md`](BACKGROUND_PLAYBACK.md)).

## Linux — pacote `.deb` (recomendado)

O `.deb` instala:

- `/opt/audio-network-stream/` — executável e bibliotecas empacotadas;
- `/usr/bin/audio-network-stream` — atalho de linha de comando;
- `/usr/share/applications/audio-network-stream.desktop` — entrada no menu de
  aplicativos;
- ícones em `/usr/share/icons/hicolor/`;
- `/usr/lib/systemd/user/audio-network-stream.service` — unidade **opcional**
  para iniciar com a sessão gráfica;
- documentação em `/usr/share/doc/audio-network-stream/`.

Instalação:

```bash
sudo apt install ./audio-network-stream_1.0.1_amd64.deb
# ou: sudo dpkg -i audio-network-stream_1.0.1_amd64.deb && sudo apt -f install
```

Uso:

```bash
audio-network-stream
```

O aplicativo sobe o servidor em `http://localhost:8765`, inicia a bandeja do
sistema (quando há backend gráfico) e abre o painel no navegador padrão.

> **GNOME**: ícones de bandeja de aplicativos tradicionais exigem a extensão
> *AppIndicator and KStatusNotifierItem Support*. Sem ela, o aplicativo continua
> funcionando e o painel fica acessível em `http://localhost:8765/admin`.
> Nos logs (`~/.local/state/audio-network-stream/logs/audio-network-stream.log`)
> há o registro de backend da bandeja indisponível, quando for o caso.

Verificação rápida:

```bash
audio-network-stream --version
audio-network-stream --diagnostics
curl http://localhost:8765/api/public
```

Para descobrir o IP e abrir o cliente em outro aparelho, use o QR Code do
painel ou `audio-network-stream --open`.

### Iniciar automaticamente com a sessão gráfica (opcional)

O pacote inclui uma unidade systemd de usuário que sobe o servidor sem abrir o
navegador e sem bandeja (`--no-browser --no-tray`):

```bash
systemctl --user daemon-reload
systemctl --user enable --now audio-network-stream.service
systemctl --user status audio-network-stream.service
journalctl --user -u audio-network-stream.service -f
```

Para desativar: `systemctl --user disable --now audio-network-stream.service`.
Se preferir a bandeja, use o autostart do seu ambiente desktop apontando para
`audio-network-stream --no-browser` (o painel não abre sozinho, mas a bandeja
sim).

### Remover o `.deb`

```bash
sudo apt remove audio-network-stream
# a configuração do usuário permanece:
rm -rf ~/.config/audio-network-stream ~/.local/state/audio-network-stream
```

## Linux — AppImage

O AppImage é um único arquivo executável, sem instalação:

```bash
chmod +x AudioNetworkStream-1.0.1-x86_64.AppImage
./AudioNetworkStream-1.0.1-x86_64.AppImage
```

- Requer FUSE 2 (`libfuse2` no Debian 12/Ubuntu 22.04; no Debian 13/Ubuntu
  24.04 instale `libfuse2t64`). Sem FUSE, execute com
  `--appimage-extract-and-run` (extrai para uma pasta temporária a cada
  execução) ou defina `APPIMAGE_EXTRACT_AND_RUN=1`.
- O AppImage não registra ícone no menu nem atalho: crie um `.desktop` seu ou
  use o `.deb` se quiser integração com o sistema.
- Também depende de `libportaudio2` e `pulseaudio-utils` instalados no sistema
  (o AppImage inclui Python e as bibliotecas Python, não os utilitários de
  áudio do sistema).

No ambiente de desenvolvimento o AppImage foi executado com
`APPIMAGE_EXTRACT_AND_RUN=1` (sem FUSE); o modo com FUSE não foi exercitado.

## Windows — instalador ou versão portátil

Arquivos gerados pelo workflow **Build Windows** (GitHub Actions) ou por
`packaging\windows\build_windows.ps1` em uma máquina Windows:

- `AudioNetworkStream-Setup-1.0.1-x64.exe` — instalador Inno Setup, instala
  **por usuário** (não pede administrador) em
  `%LOCALAPPDATA%\Programs\Audio Network Stream` (ou no diretório escolhido),
  cria atalho no Menu Iniciar e, opcionalmente, na área de trabalho.
- `AudioNetworkStream-1.0.1-portable-x64.zip` — pasta portátil; extraia e
  execute `AudioNetworkStream.exe`.

Passos:

1. Execute o instalador (o Windows pode exibir o aviso do SmartScreen porque o
   executável não é assinado digitalmente; clique em *Mais informações* →
   *Executar assim mesmo*).
2. Na primeira execução, o Windows Defender Firewall pode pedir permissão de
   rede. Marque **Redes privadas** (a rede de casa/escritório) e permita. Sem
   isso, celulares e outros computadores não conseguem acessar a página do
   cliente nem enviar tráfego WebRTC.
3. O aplicativo fica na bandeja do sistema (ícone perto do relógio; pode estar
   na seta de ícones ocultos). O painel abre em `http://localhost:8765/admin`.
4. Para abrir o painel depois: clique com o botão direito no ícone da bandeja →
   *Abrir painel de controle*, ou execute novamente o atalho.

Regras de firewall manualmente (PowerShell como administrador), se necessário:

```powershell
New-NetFirewallRule -DisplayName "Audio Network Stream" -Direction Inbound `
  -Program "$env:LOCALAPPDATA\Programs\Audio Network Stream\AudioNetworkStream.exe" `
  -Profile Private -Action Allow
```

Ajuste o caminho se instalou em outro diretório. A regra acima libera TCP
(HTTP/sinalização) e UDP (WebRTC) para o programa na rede privada.

> O instalador e o executável Windows não foram gerados/testados neste ambiente
> Linux. O workflow `Build Windows` (`.github/workflows/build-windows.yml`) e o
> script `packaging\windows\build_windows.ps1` executam os mesmos passos em
> Windows: instalar dependências, rodar testes, PyInstaller, zip portátil e
> Inno Setup.

Desinstalação: *Configurações → Aplicativos → Audio Network Stream → Desinstalar*
ou o atalho de desinstalação. A configuração do usuário em
`%APPDATA%\AudioNetworkStream` não é apagada; remova-a manualmente se quiser
zerar as preferências.

## Instalação a partir do código-fonte (Linux e Windows)

Desenvolvimento, testes e detalhes: [`DEVELOPMENT.md`](DEVELOPMENT.md).
Resumo:

```bash
# Linux
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
sudo apt install libportaudio2 pulseaudio-utils     # se ainda não tiver
.venv/bin/audio-network-stream

# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\audio-network-stream.exe
```

Requer Python 3.11 ou mais recente (testado com 3.13.5).

## Firewall e portas

| Porta / protocolo | Direção | Uso |
| --- | --- | --- |
| **TCP 8765** (configurável; 1024–65535) | Entrada no transmissor | HTTP: painel, página do cliente, API, WebSocket de sinalização e `/ws/admin`. |
| **UDP efêmeras** (intervalo do sistema operacional) | Entrada e saída no transmissor e nos ouvintes | Mídia WebRTC (ICE/STUN, DTLS, SRTP). No Linux, o padrão costuma ser `32768–60999`; no Windows, `49152–65535`. O navegador do ouvinte também abre portas UDP locais. |

O WebRTC escolhe portas UDP dinamicamente; não há uma porta fixa de mídia. Na
maioria das redes domésticas, ao liberar o **programa** (Windows) ou o tráfego
da máquina na rede local (Linux), tudo funciona. Se você usa firewall no Linux:

```bash
# UFW (Ubuntu/Debian)
sudo ufw allow 8765/tcp comment 'Audio Network Stream HTTP'
sudo ufw allow 32768:60999/udp comment 'Audio Network Stream WebRTC'

# firewalld (Fedora/RHEL/Arch com firewalld)
sudo firewall-cmd --permanent --add-port=8765/tcp
sudo firewall-cmd --permanent --add-port=32768-60999/udp
sudo firewall-cmd --reload
```

> O intervalo UDP do Linux pode variar (`cat /proc/sys/net/ipv4/ip_local_port_range`).
> Em redes com múltiplos transmitters ou muitos ouvintes, abrir todo o intervalo
> UDP para a rede local é a opção mais compatível.

Se a rede tiver **isolamento de clientes** (AP isolation / client isolation —
comum em Wi-Fi de hotéis, empresas e redes de visitantes), os aparelhos não
conseguem trocar tráfego entre si e o WebRTC não conecta; use a mesma rede
privada do transmissor.

## Rede

- Transmissor e ouvintes precisam estar na **mesma rede local** (mesmo
  roteador/sub-rede). Não há STUN/TURN: não funciona entre redes diferentes nem
  pela internet.
- O QR Code e a URL do cliente usam o IP do transmissor na interface escolhida
  (automática ou manualmente no painel, em *Configurações → Rede*).
- Ao mudar de rede (ex.: trocar de Wi-Fi), o aplicativo detecta a mudança e
  atualiza o QR Code/URL. Se você havia escolhido manualmente uma interface que
  deixou de existir, a seleção volta para automática.
- VPNs e adaptadores virtuais podem ser escolhidos por engano; se o QR apontar
  para um IP errado, selecione manualmente a interface correta no painel.

## Onde ficam configuração e logs

| | Linux | Windows |
| --- | --- | --- |
| Configuração | `~/.config/audio-network-stream/config.json` | `%APPDATA%\AudioNetworkStream\config.json` |
| Segredo dos tokens | `~/.config/audio-network-stream/secret.key` | `%APPDATA%\AudioNetworkStream\secret.key` |
| Logs | `~/.local/state/audio-network-stream/logs/audio-network-stream.log` | `%LOCALAPPDATA%\AudioNetworkStream\logs\audio-network-stream.log` |
| Trava de instância | `~/.config/audio-network-stream/instance.lock` | `%APPDATA%\AudioNetworkStream\instance.lock` |

Variáveis de ambiente `ANS_CONFIG_DIR`, `ANS_LOG_DIR` e `ANS_WEB_DIR`
redirecionam esses caminhos (útil em testes e instalações portáteis).

## Verificação pós-instalação

```bash
audio-network-stream --version          # ex.: Audio Network Stream 1.0.1
audio-network-stream --diagnostics      # pastas, Python, interface web, modo empacotado
curl http://localhost:8765/api/public   # JSON público (nome, versão, perfil, se há senha)
```

No painel, o VU Meter deve se mover ao reproduzir som no computador (se a fonte
for o áudio do sistema) ou ao falar no microfone (se a fonte for uma entrada).
Problemas? Veja [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md).
