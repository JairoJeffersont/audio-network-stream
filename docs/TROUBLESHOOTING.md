# Solução de problemas

## Diagnóstico rápido

1. **Versão e pastas**:

   ```bash
   audio-network-stream --diagnostics
   ```

   Mostra versão, Python, pasta de configuração, pasta de logs, diretório web e
   se está empacotado (PyInstaller).

2. **Servidor responde localmente?**

   ```bash
   curl http://localhost:8765/api/public
   ```

   Deve devolver um JSON com `app`, `station_name`, `stream` etc.

3. **Logs**:

   - Linux: `~/.local/state/audio-network-stream/logs/audio-network-stream.log`
   - Windows: `%LOCALAPPDATA%\AudioNetworkStream\logs\audio-network-stream.log`

   O painel também mostra o caminho dos logs no rodapé de *Servidor e
   identificação*. Para mais detalhes, inicie com `--log-level DEBUG`.

4. **Instância única**: só existe um transmissor por usuário. Se já houver um
   rodando, abrir de novo apenas abre o painel da instância existente
   (`audio-network-stream --open` faz o mesmo sem subir outro processo).

5. **Teste real de ponta a ponta** (para desenvolvedores):

   ```bash
   pytest -m "not slow and not browser" -q   # inclui 14 testes WebRTC E2E
   ```

## O painel não abre / página em branco

- Confirme que o aplicativo está rodando (ícone na bandeja ou processo
  `audio-network-stream`).
- Acesse `http://localhost:8765/admin` (não use o IP da LAN: o painel é
  bloqueado fora do loopback, retornando 403 — isso é intencional).
- Se alterou a porta no painel, o servidor reinicia na nova porta; use
  `http://localhost:<nova-porta>/admin`. O painel mostra um aviso com o link
  para a nova porta.
- Verifique se outro programa está usando a porta 8765. O erro registrado é
  semelhante a *“Não foi possível escutar em 0.0.0.0:8765 (…). A porta pode
  estar em uso por outro programa.”* Libere a porta ou inicie com `--port 8766`
  (ou mude a porta em *Servidor e identificação* pela instância que ainda
  estiver acessível).
- Em Linux, se o navegador não abriu automaticamente, rode
  `audio-network-stream --open` ou abra a URL manualmente. Verifique se
  `xdg-open` existe e se há um navegador padrão configurado.
- Arquivos estáticos ausentes (HTML sem estilo/JS) em builds empacotados
  normalmente indicam `web/` fora do pacote; o comando `--diagnostics` mostra o
  caminho resolvido para a interface web. Reinstale o pacote.

## O aplicativo fecha sozinho ou não inicia

- **Segunda instância**: é esperado que ela apenas abra o painel da primeira e
  termine.
- **Porta ocupada**: veja acima.
- **Configuração corrompida**: se `config.json` estiver inválido, o aplicativo
  preserva o arquivo como `config.json.corrupt-<timestamp>`, usa os padrões e
  registra o ocorrido no log. Para zerar tudo, feche o aplicativo e remova
  `config.json` e `secret.key` da pasta de configuração.
- **Windows**: o executável é gráfico (sem console). Erros fatais aparecem em
  uma caixa de diálogo e no arquivo de log. Para ver a saída em tempo real,
  rode a partir do código-fonte (`python -m audio_network_stream --log-level
  DEBUG`).

## Não aparece nenhuma fonte de áudio / lista vazia

- **Linux**:
  - Instale `pulseaudio-utils` (fornece `pactl` e `parec`):
    `sudo apt install pulseaudio-utils`.
  - Confirme que o servidor de som responde: `pactl info` e
    `pactl list sources short`. Em PipeWire, o pacote `pipewire-pulse` (ou
    `wireplumber`) precisa estar rodando na sessão do usuário.
  - Se o aplicativo estiver rodando como outro usuário/serviço de sistema ou
    sem `XDG_RUNTIME_DIR`/`PULSE_SERVER` da sua sessão, ele não enxerga o
    servidor de som. Rode como o mesmo usuário da sessão gráfica.
  - O fallback PortAudio requer `libportaudio2`; sem `parec`, monitores de
    saída (áudio do sistema) podem não aparecer.
- **Windows**:
  - WASAPI loopback (`PyAudioWPatch`) e PortAudio (`sounddevice`) são
    necessários; o build Windows os inclui. Confirme no log se há erro de
    importação.
  - Dispositivos desabilitados no Painel de Controle de Som não aparecem.
- Clique em **Atualizar dispositivos** no painel depois de conectar um
  microfone/headset.
- Em *Fontes de áudio*, o grupo **Áudio do sistema** pode ficar vazio se o
  backend atual não expõe loopback (ex.: somente PortAudio no Linux).

## VU Meter parado / "Sem sinal"

- O VU do painel mede o sinal da **fonte selecionada**. Se a fonte for o áudio
  do sistema e nada estiver tocando, o nível fica em silêncio.
- Reproduza um som no computador e observe o VU do painel (a
  pré-visualização funciona mesmo com a transmissão parada, se a opção estiver
  ativa).
- Se o VU do painel mexe mas o ouvido não recebe nada, o problema está na
  transmissão/rede (seção “O cliente conecta, mas não toca”).
- Se o VU do painel não mexe nem com som tocando, a fonte capturada está
  errada ou silenciosa: escolha outra fonte (por exemplo, um monitor
  `*.monitor` correto no Linux) ou verifique o mute/volume do dispositivo no
  sistema.

## O celular/outro computador não abre a página do cliente

1. Confirme que o aparelho está na **mesma rede local** do transmissor (mesmo
   SSID/rede; redes de convidados ou VLANs diferentes não funcionam).
2. Use a URL exibida no painel (ex.: `http://192.168.1.25:8765`), não
   `localhost`.
3. **Firewall do transmissor**: permita TCP 8765 e tráfego UDP do aplicativo
   na rede privada (veja [`INSTALLATION.md`](INSTALLATION.md#firewall-e-portas)).
   No Windows, aceite o prompt “Redes privadas” na primeira execução; se você
   recusou, crie a regra manualmente.
4. **Isolamento de clientes** (AP isolation) em Wi-Fi de visitantes/empresas
   impede que aparelhos conversem entre si. Teste em uma rede doméstica ou
   desative o isolamento.
5. **IP errado**: VPN, Docker, VirtualBox, adaptadores virtuais ou múltiplas
   interfaces podem fazer o app escolher outro endereço. No painel, em *Acesso
   dos ouvintes → Interface de rede*, selecione manualmente a interface
   correta (ex.: `wlan0`, `enp3s0`). O QR Code e a URL são atualizados.
6. Teste do próprio transmissor: `curl http://<ip-da-LAN>:8765/api/public`
   deve responder. Se responder localmente mas não de outro aparelho, é
   firewall/rede.
7. O aparelho não pode estar em dados móveis (4G/5G) nem em outra rede; não há
   acesso pela internet.

## O cliente conecta, mas não toca nada

- **Transmissão parada**: o cliente mostra “Pausada” ou “A transmissão está
  parada no momento”. Clique em **Iniciar transmissão** no painel.
- **Limite de ouvintes**: o cliente mostra que o limite foi atingido; aumente
  o limite em *Segurança e acesso* ou desconecte alguém.
- **Toque em Ouvir**: navegadores móveis exigem um gesto do usuário para
  iniciar o áudio. Se a página foi recarregada, toque no botão principal.
- **Volume/rota de saída do aparelho**: verifique volume de mídia, modo
  silencioso e saída Bluetooth/cast.
- **Player pausado**: depois de pausar pelos controles de mídia, toque no
  botão do player para retomar.
- **Rede fraca**: veja as métricas no cliente (RTT, perda, jitter). Perda alta
  ou “Reconectando…” constante indica Wi-Fi ruim ou firewall bloqueando UDP.
  Se o WebSocket conecta (a página mostra o nome da estação) mas a mídia não
  chega, verifique se o firewall permite **UDP** de/para o transmissor (o
  WebRTC usa portas UDP efêmeras).
- No painel, o ouvinte aparece como *Conectado* e os **quadros enviados**
  aumentam? Se não aumentam, a sessão WebRTC não subiu (veja o estado e os
  códigos no log com `--log-level DEBUG`).
- **VU local do cliente** mexe? Se mexe, o áudio está chegando; o problema é
  saída de som/volume do aparelho ou política de autoplay do navegador.

## O áudio está em mono mesmo escolhendo perfil estéreo

1. **Confirme o perfil ativo**: o chip do cliente deve mostrar *estéreo*
   (por exemplo “Equilibrada · 64 kbps · estéreo”) e o painel deve indicar
   “Transmitindo em … estéreo”. Em *Personalizada*, verifique se **Canais** está
   em **2 (estéreo)**. Ao trocar o perfil, as sessões são encerradas e o cliente
   reconecta sozinho em cerca de 1 s; aguarde voltar para *Reproduzindo ao vivo*.
2. **A fonte precisa ter canais diferentes**: microfones comuns são mono e
   muitos efeitos/sons do sistema também. No painel e no cliente, o VU mede L e
   R separadamente; reproduza uma música estéreo e confira se os dois lados se
   movem de forma diferente. Se o VU do painel já mostrar os mesmos valores ou
   um lado mudo, o problema está antes do transmissor:
   - **Linux**: `pactl list sinks` deve mostrar o monitor escolhido com
     `Channel Map: front-left,front-right` e taxa com `2ch`; aplicativos de
     origem ou filtros do PipeWire/PulseAudio podem estar mixando para mono.
   - **Windows**: em *Configurações → Sistema → Som*, o dispositivo de saída
     usado pelo loopback WASAPI precisa estar configurado em estéreo (2 canais)
     e não em mono.
3. **Saída do aparelho ouvinte**: fones/caixas e o sistema precisam reproduzir
   em estéreo. Desative **Áudio mono** nas opções de acessibilidade do Android,
   iOS/iPadOS ou Windows; no Bluetooth, perfis de mão livre (HSP/HFP) são mono —
   use A2DP ou o teste com fone com fio. Um alto-falante com um único alto-falante
   físico não reproduz a separação estéreo.
4. **Cliente atualizado (cache/PWA)**: a correção de negociação SDP está no
   `client.js` a partir da versão 1.0.1. Recarregue a página com
   `Ctrl+Shift+R` (ou limpe o cache do site) ou feche e reabra o PWA instalado.
   O service worker `ans-shell-v2` substitui o cache antigo na próxima
   ativação; se o PWA continuar com a versão anterior, remova o aplicativo
   instalado e adicione novamente. O transmissor também precisa estar na 1.0.1
   (reinicie o aplicativo após atualizar o pacote).
5. **O perfil Econômica é mono de propósito** (32 kbps, 1 canal). Para estéreo
   use Equilibrada, Alta qualidade ou Personalizada com 2 canais.

## O áudio corta, atrasa ou “robótico”

- **Wi-Fi**: prefira 5 GHz, aproxime o aparelho do roteador e evite muitos
  clientes baixando dados ao mesmo tempo.
- **Perfil**: use *Econômica* (32 kbps mono) em redes ruins; *Alta qualidade*
  (128 kbps) exige rede estável. O FEC está ativo por padrão nos perfis fixos.
- **Buffer de reprodução**: aumente em *Personalizada* (ex.: 150–250 ms) para
  redes instáveis; reduza para menor latência em rede boa.
- **Latência**: o atraso total percebido soma captura + codificação
  (`ptime` + buffering do Opus) + rede + buffer do player no navegador. Em LAN
  estável, o RTT medido costuma ser de poucos milissegundos, mas o atraso
  audível (comparado ao som local) é maior que o RTT. Não há sincronização
  labial nem compensação de latência do dispositivo.
- **Muitos ouvintes**: cada ouvinte recebe um fluxo unicast próprio; a saída de
  rede do transmissor e o Wi-Fi compartilhado são o limite.
- **Quadros descartados** altos para um ouvinte específico indicam que aquele
  cliente está lento/sem rede; os demais não são afetados.
- **Cliente/transmissor com pouca CPU**: use um perfil mais leve (Econômica) ou
  reduza o número de ouvintes.

## O áudio distorce / indicador “Clipping”

- *Clipping* acende quando alguma amostra capturada atinge o fundo de escala
  (|amostra| ≥ 32767). Reduza o volume da fonte no sistema ou escolha outra
  fonte. O transmissor não aplica compressão/limitação automática.

## Senha de acesso não funciona

- A senha é definida em *Segurança e acesso*. O mínimo é **4 caracteres**.
- Se você esqueceu a senha, entre no painel (local) e defina outra ou remova a
  senha: não há recuperação porque só o hash é armazenado.
- Muitas tentativas erradas (padrão: 8 por minuto por IP) bloqueiam
  temporariamente com “Muitas tentativas”. Aguarde um minuto ou ajuste o limite
  no painel.
- Trocar/remover a senha desconecta os ouvintes atuais com o aviso de alteração
  de senha; é preciso tocar em *Tentar agora* e, se houver senha, digitá-la
  novamente.
- Tokens de ouvintes expiram conforme *Validade do token* (padrão 12 h); ao
  expirar, o cliente pede a senha de novo.

## Bandeja do sistema não aparece (Linux)

- O ícone depende do backend do desktop: AppIndicator/StatusNotifier no GNOME
  requer a extensão *AppIndicator and KStatusNotifierItem Support*; em X11 sem
  AppIndicator, o pystray pode usar XEmbed (requer `python-xlib`); em Wayland
  puro sem AppIndicator, a bandeja pode não existir.
- Isso **não** derruba o servidor: o painel continua em
  `http://localhost:8765/admin`. O log registra o motivo da indisponibilidade.
- Use `--no-tray`/`--headless` para rodar sem bandeja de propósito (por exemplo,
  como serviço systemd de usuário).

## No Windows

- **SmartScreen**: o executável não é assinado; use *Mais informações* →
  *Executar assim mesmo*. Em ambientes corporativos, peça ao administrador para
  assinar o binário ou liberar por política.
- **Firewall**: aceite o prompt em redes privadas; se a janela não apareceu,
  crie a regra (veja INSTALLATION.md). Marque a rede do Windows como “Privada”
  (não “Pública”), ou crie a regra para o perfil privado.
- **Sem áudio do sistema**: confirme que a saída padrão é um dispositivo WASAPI
  ativo e que o build inclui `PyAudioWPatch`; dispositivos exclusivos (modo
  exclusivo/ASIO) podem não ser capturáveis por loopback WASAPI.
- **Não consegue abrir o `.exe`/instalador**: verifique se é x64, se o download
  não foi bloqueado (propriedades do arquivo → *Desbloquear*) e se o antivírus
  não colocou em quarentena (falso positivo comum em executáveis PyInstaller
  não assinados).
- **Build a partir do código**: `pip install -e ".[dev]"` no Windows instala
  `PyAudioWPatch` automaticamente (marcador `sys_platform == 'win32'`); compile
  com `packaging\windows\build_windows.ps1`.

## Reprodução em segundo plano para quando a tela bloqueia (celular)

Isso é uma limitação do navegador/sistema, não um defeito do transmissor. Veja
[`BACKGROUND_PLAYBACK.md`](BACKGROUND_PLAYBACK.md) para o que funciona em cada
plataforma, por que PWA/Wake Lock não aparecem em HTTP na LAN e o que fazer.

## O teste de navegador foi pulado

`pytest -m browser` é pulado automaticamente se o Google Chrome não for
encontrado em `/usr/bin/google-chrome`, `/usr/bin/google-chrome-stable`,
`/opt/google/chrome/google-chrome` ou no `PATH`. Instale o Chrome (ou ajuste o
ambiente) para executá-lo. O teste usa o Playwright Python, mas não o Chromium
do Playwright: ele inicia o Chrome do sistema em modo headless.

## Ainda não resolveu?

Gere um pacote de diagnóstico com:

```bash
audio-network-stream --version
audio-network-stream --diagnostics
# Linux
tail -n 100 ~/.local/state/audio-network-stream/logs/audio-network-stream.log
pactl info; pactl list sources short
```

Ao relatar um problema, informe sistema operacional, navegador do ouvinte, se
está na mesma rede, o trecho relevante do log e as métricas exibidas no painel.
