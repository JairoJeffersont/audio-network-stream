# Guia do usuário

Este guia explica como usar o Audio Network Stream no dia a dia: iniciar a
transmissão, escolher a fonte, conectar ouvintes pelo QR Code, ajustar qualidade
e segurança e entender as métricas exibidas.

## Conceitos básicos

- **Transmissor**: o computador com o aplicativo instalado. Ele captura o áudio,
  codifica em Opus e serve o painel e a página do cliente.
- **Painel**: interface administrativa em `http://localhost:8765/admin`, visível
  **apenas no próprio computador transmissor**.
- **Ouvintes**: celulares, tablets e computadores na mesma rede local que abrem
  a página do cliente (lendo o QR Code ou digitando a URL). Não instalam nada
  obrigatoriamente.
- **Transmissão ativa** significa que o transmissor está capturando e enviando
  áudio. **Parar a transmissão** não desconecta os ouvintes: eles ficam em
  espera e retomam quando você iniciar de novo. **Fechar o aplicativo** encerra
  tudo.

## Iniciando

1. Abra o Audio Network Stream (menu de aplicativos, atalho ou
   `audio-network-stream` no terminal).
2. O painel abre no navegador em `http://localhost:8765/admin`. O aplicativo
   permanece ativo na bandeja do sistema; fechar a aba do navegador **não**
   interrompe a transmissão nem o servidor.
3. No painel, escolha a fonte de áudio e clique em **Iniciar transmissão**.
4. Mostre o QR Code da seção **Acesso dos ouvintes** para os aparelhos na mesma
   rede Wi-Fi/cabeada. Ao escanear, o navegador abre a página do cliente; toque
   em **Ouvir**.

### Menu da bandeja do sistema

Clique com o botão direito (ou esquerdo, conforme o ambiente) no ícone:

- **Audio Network Stream — \<status\>** (informativo);
- **Abrir painel de controle**;
- **Iniciar transmissão** / **Parar transmissão** (habilitados conforme o
  estado);
- **Reiniciar servidor**;
- **Sair** (encerra o servidor e os ouvintes).

Se o ambiente não tiver backend de bandeja (por exemplo, GNOME sem extensão
AppIndicator ou sessão sem interface gráfica), o aplicativo continua rodando
normalmente e o painel segue acessível pela URL local. O aviso fica no log.

## O painel administrativo

### Cabeçalho e estado

- **Indicador de estado**: *No ar* (transmitindo), *Parada* ou *Erro*.
- **Subtítulo**: nome da estação, perfil de qualidade em uso (bitrate, canais,
  `ptime`), número de ouvintes e limite.
- **VU Meter**: nível de saída em dBFS (RMS e pico por canal) com indicadores
  de **Clipping** e **Sem sinal**. O VU mostra o sinal capturado mesmo com a
  transmissão parada (pré-visualização), desde que a opção *Manter
  pré-visualização do VU com a transmissão parada* esteja ativa.
- **Botões**: *Iniciar transmissão* / *Parar transmissão*.

### Acesso dos ouvintes

- **URL de acesso**: endereço que os ouvintes devem abrir, por exemplo
  `http://192.168.1.25:8765`. No próprio computador, `http://localhost:8765`
  abre o painel (para o administrador); pela rede local, o mesmo endereço abre
  a página do cliente.
- **Copiar URL**: copia o endereço para a área de transferência.
- **QR Code**: gerado a partir da URL acima. Se a rede mudar (outro Wi-Fi, IP
  novo, troca de interface), o QR é atualizado automaticamente.
- **Interface de rede**: *Automática (recomendada)* escolhe a interface com
  melhor pontuação (Ethernet/Wi-Fi privada com rota padrão). Você pode fixar
  uma interface (útil quando há VPN ou adaptadores virtuais). Interfaces
  loopback não aparecem.

### Fontes de áudio

O painel lista os dispositivos detectados, agrupados em:

- **Áudio do sistema** (loopback): o que está tocando no computador. No Linux
  corresponde aos monitores do PulseAudio/PipeWire (`*.monitor`); no Windows é
  capturado por WASAPI loopback (saída padrão ou dispositivo escolhido).
- **Entradas de áudio**: microfones, interfaces de som, entradas de linha etc.

Selecione a fonte desejada; a troca pode ser feita com a transmissão ativa
(nesse caso as sessões são renegociadas e os clientes reconectam sozinhos).
Use **Atualizar dispositivos** se conectar um microfone ou fone depois de abrir
o painel.

> **Linux**: a captura usa `parec`/`pactl`. Se o pacote `pulseaudio-utils` não
> estiver instalado, o aplicativo tenta o PortAudio (`libportaudio2`), que
> normalmente não expõe monitores de saída — para áudio do sistema, instale
> `pulseaudio-utils`.

### Qualidade do áudio

| Perfil | Bitrate | Canais | `ptime` | FEC | Buffer | Indicado para |
| --- | --- | --- | --- | --- | --- | --- |
| **Econômica** | 32 kbps | mono | 20 ms | sim | 100 ms | Wi-Fi congestionado, muitos ouvintes, voz/podcast. |
| **Equilibrada** (padrão) | 64 kbps | estéreo | 20 ms | sim | 80 ms | Uso geral e música com bom equilíbrio. |
| **Alta qualidade** | 128 kbps | estéreo | 20 ms | sim | 100 ms | Música em Wi-Fi estável, poucos ouvintes. |
| **Personalizada** | 16–256 kbps | mono/estéreo | 10/20/40 ms | opcional | 0–500 ms | Ajuste fino conforme a rede. |

- `ptime` menor (10 ms) reduz a latência de pacotização, mas gera mais pacotes
  por segundo (mais cabeçalhos e processamento); com 10 ms o modo do Opus é
  `lowdelay`.
- Buffer de reprodução: sugestão de folga usada pelo player do cliente (fila
  de jitter/atenuação). Valores maiores toleram redes instáveis ao custo de
  mais latência.
- **Trocar o perfil com ouvintes conectados encerra as sessões atuais** (o
  cliente avisa "qualidade foi alterada" e reconecta automaticamente com o novo
  perfil). O mesmo vale para troca de fonte e de buffer.
- **Estéreo real**: nos perfis de 2 canais o transmissor envia os canais
  esquerdo e direito separados quando a fonte tem canais distintos (música
  estéreo no áudio do sistema, por exemplo). Microfones mono e sons mono soam
  iguais nos dois lados. No cliente, o VU mostra L e R separados em estéreo e
  apenas M em mono. Se o som continuar mono mesmo com perfil estéreo, veja
  [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md#o-áudio-está-em-mono-mesmo-escolhendo-perfil-estéreo).

### Ouvintes conectados

Cada linha da tabela mostra:

- **Ouvinte**: nome do dispositivo/navegador; IP; navegador e sistema
  operacional; tipo (celular, tablet, desktop).
- **Estado**: *Conectado* (recebendo áudio), *Conectando*, *Reconectando*,
  *Em espera* (transmissão parada ou aguardando) e outros estados internos.
- **Reprodução**: se o cliente informou que está reproduzindo.
- **Conexão**: RTT (ms), jitter (ms), perda (%), bitrate (kbps) e qualidade
  (Excelente/Boa/Razoável/Ruim/Desconhecida).
- **Áudio**: quadros enviados, quadros descartados na fila (indica cliente lento
  ou rede saturada) e tempo conectado.
- **Ação**: **Desconectar** remove apenas aquele ouvinte. Ele vê a mensagem
  *Você foi desconectado* e só volta se tocar em *Tentar agora*.

As métricas são **reais**, coletadas do `RTCPeerConnection` de cada sessão a
cada 2 segundos. Campos sem amostra aparecem como "—" (nunca são inventados).

#### Como interpretar as métricas

- **RTT**: ida e volta entre transmissor e ouvinte. Em LAN, normalmente
  1–20 ms; Wi-Fi ruim pode passar de 50 ms.
- **Jitter**: variação no atraso dos pacotes. Acima de ~30 ms indica rede
  instável.
- **Perda**: percentual de pacotes perdidos. Qualquer perda persistente acima
  de 1% degrada o áudio (o FEC e o Opus amenizam).
- **Bitrate**: medido em nível IP (inclui cabeçalhos RTP/UDP/IP/SRTP), por isso
  fica acima do bitrate nominal do Opus (ex.: perfil Equilibrada de 64 kbps
  costuma marcar ~80 kbps).
- **Qualidade**: classificação automática a partir dos limites de perda, RTT e
  jitter:
  - *Excelente*: perda < 0,5%, RTT ≤ 40 ms, jitter ≤ 12 ms;
  - *Boa*: perda < 2%, RTT ≤ 90 ms, jitter ≤ 30 ms;
  - *Razoável*: perda < 5%, RTT ≤ 180 ms, jitter ≤ 60 ms;
  - *Ruim*: acima desses valores.

### Segurança e acesso

- **Senha de acesso dos ouvintes**: opcional. Com senha ativa, o cliente pede a
  senha antes de conectar e a sinalização exige um token temporário. Ao definir
  uma senha nova ou removê-la, os ouvintes conectados são desconectados com o
  aviso de alteração de senha (precisam reconectar). A senha é armazenada só
  como hash PBKDF2; não é possível recuperá-la, apenas trocá-la.
- **Limite de ouvintes simultâneos**: 1 a 64 (padrão 16). Acima do limite, novos
  clientes recebem "limite de ouvintes atingido".
- **Validade do token**: 1 a 168 horas (padrão 12 h) — por quanto tempo um
  ouvinte autenticado pode reconectar sem digitar a senha de novo.
- **Tentativas de senha por minuto**: 1 a 60 (padrão 8) por IP. Excedeu, recebe
  "muitas tentativas".

> O painel e a API administrativa nunca ficam acessíveis pela rede local,
> mesmo com senha. Use o Audio Network Stream somente em redes locais
> confiáveis — não faça redirecionamento de portas na internet.

### Servidor e identificação

- **Nome da estação**: aparece no painel, na página do cliente e na Media
  Session.
- **Porta do servidor**: 1024–65535 (padrão 8765). Alterar a porta reinicia o
  servidor automaticamente.
- **Abrir o painel no navegador ao iniciar**: pode ser desligado (útil para
  iniciar direto na bandeja).
- **Reiniciar servidor**: ação manual (também útil depois de mudar a rede).

### Preferências de áudio

- **Pré-visualizar o VU Meter com a transmissão parada**: captura leve só para
  o medidor (desligue se não quiser capturar áudio com a transmissão parada).
- **Retomar a transmissão ao abrir o aplicativo**: se estava ativa ao fechar,
  volta automaticamente na próxima execução.

## A página do cliente (ouvinte)

O ouvinte acessa `http://<ip-do-transmissor>:8765` (ou `/client`):

- **Ouvir**: botão principal. Se houver senha, abre o campo de senha.
- **VU Meter local**: nível do áudio que está chegando ao navegador.
- **Métricas reais**: RTT, bitrate, perda, jitter, qualidade, buffer sugerido e
  tempo de sessão.
- **Conexão**: mostra o estado (Pronto para ouvir, Conectando, Reproduzindo ao
  vivo, Pausada, Reconectando, Desconectado etc.) e detalhes.
- **Ouvindo em segundo plano**: botão para instalar como aplicativo (PWA,
  quando o navegador oferece) e interruptor **Manter tela ligada** (Screen Wake
  Lock, quando suportado).
- **Tema claro/escuro** no canto superior.

Comportamentos importantes:

- **Pausa da transmissão**: se o transmissor parar, o cliente mostra "Pausada"
  e volta a tocar sozinho quando a transmissão for retomada.
- **Reconexão automática**: quedas de rede, reinício do servidor, troca de
  qualidade/fonte e perda de pacotes levam a novas tentativas com espera
  crescente. O texto "Reconectando…" indica isso.
- **Desconectado pelo transmissor**: mostra "Você foi desconectado" e **não**
  reconecta sozinho; o botão *Tentar agora* inicia uma nova sessão.
- **Limite de ouvintes** ou **transmissão parada**: mensagens específicas com
  orientação; o botão *Tentar agora* aparece quando cabe ao ouvinte agir.
- **Sair/Parar**: ao parar manualmente, o cliente envia `bye` e encerra a
  sessão; o botão volta a ser *Ouvir*.

## Limites e comportamentos conhecidos

| Item | Valor / comportamento |
| --- | --- |
| Ouvintes simultâneos | 1–64 (padrão 16); cada um consome ~bitrate do perfil + cabeçalhos. |
| Porta HTTP | 1024–65535 (padrão 8765). |
| Timeout de inatividade da sinalização | 5 min (padrão do controlador); clientes ativos enviam ping a cada 15 s. |
| Tokens de ouvintes | Validade 1–168 h (padrão 12 h). |
| Tamanho da fila por cliente | `max(2, buffer_ms / ptime_ms)` quadros; descarta o mais antigo quando cheia. |
| Redes suportadas | Somente LAN (mesma sub-rede). Sem STUN/TURN. |
| Navegadores | Chrome/Edge/Firefox/Safari atuais; instalação PWA e segundo plano variam (veja [`BACKGROUND_PLAYBACK.md`](BACKGROUND_PLAYBACK.md)). |
| Alterar qualidade/fonte/buffer | Desconecta os ouvintes atuais; eles reconectam sozinhos. |
| Fechar o navegador do painel | Não afeta o servidor nem os ouvintes. |
| Fechar o aplicativo transmissor | Encerra o servidor e avisa os ouvintes. |

## Perguntas frequentes rápidas

**O VU do painel mexe, mas o celular não toca.**
Confirme se a transmissão está ativa (botão *Iniciar transmissão* não está
visível como ação pendente), se o aparelho está na mesma rede e se o firewall
do computador permite o programa/porta. Veja
[`TROUBLESHOOTING.md`](TROUBLESHOOTING.md).

**O ouvinte não recebe o som do sistema, só silêncio.**
No Linux, verifique se está usando uma fonte `*.monitor` (Áudio do sistema) e
se `pactl`/`parec` existem; no Windows, escolha a saída correta em *Áudio do
sistema*. Em ambos os casos, o som deve estar realmente tocando no computador.

**Posso pausar a transmissão sem derrubar os ouvintes?**
Sim: *Parar transmissão* mantém as sessões em espera. Ao retomar, o áudio volta
sem reconexão. Já mudar perfil/fonte encerra e renegocia as sessões.

**Quanto de rede consome?**
Cada ouvinte consome o bitrate nominal do perfil mais os cabeçalhos de
transporte (RTP/UDP/IP/SRTP). Em uma medição real com o perfil Equilibrada
(64 kbps), o painel marcou cerca de 80 kbps por ouvinte. O tráfego é enviado
pelo transmissor para cada ouvinte individualmente (unicast).

**O celular continua tocando com a tela bloqueada?**
Depende do navegador/sistema. Veja [`BACKGROUND_PLAYBACK.md`](BACKGROUND_PLAYBACK.md).
