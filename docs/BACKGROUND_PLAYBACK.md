# Reprodução em segundo plano: o que funciona e o que não funciona

Esta é uma das limitações mais importantes de um player baseado em navegador:
**não existe uma forma de site comum garantir reprodução contínua com a tela
bloqueada ou o aplicativo em segundo plano em todos os aparelhos**. O
comportamento depende do sistema operacional, do navegador e das políticas de
economia de energia do fabricante, que mudam com o tempo e não são controladas
pelo Audio Network Stream.

Esta página documenta o que o cliente faz, o que foi efetivamente verificado e
o que esperar em cada plataforma.

## Resumo por plataforma

| Plataforma / navegador | Trocar de aba / minimizar janela | Bloquear a tela | Sair do navegador | Observações |
| --- | --- | --- | --- | --- |
| **Computador** — Chrome, Edge, Firefox | O player não pausa ao ocultar a aba (não testamos a troca de aba no navegador automatizado; a página foi verificada ativa) | O áudio continua enquanto o computador não dormir, em condições normais | Para | Não feche a aba nem deixe o PC suspender. “Economia de memória” do navegador pode descartar abas em segundo plano após muito tempo. |
| **Android** — Chrome / Firefox | Geralmente continua; o sistema pode congelar abas em segundo plano | **Não garantido**: costuma continuar com o Media Session ativo, mas fabricantes agressivos suspendem o processo | Para | Controles de mídia aparecem na notificação/tela de bloqueio quando suportados. Otimização de bateria pode interromper. |
| **iPhone / iPad** — Safari | Pode pausar ao sair do Safari ou bloquear a tela | **Não garantido** (costuma interromper) | Para | Ao voltar, o player tenta retomar; se não conseguir, é preciso tocar em Ouvir/Retomar. O sistema pode exigir novo toque. |
| **PWA instalado** | Igual ao navegador correspondente | Igual ao navegador correspondente | — | Instalação depende de suporte do navegador (veja abaixo). Não altera as regras de áudio do sistema. |
| **Desktop (aplicativo instalado)** | Sim | Sim | Sim | A forma mais confiável de ouvir continuamente é usar o navegador em um computador. |

## O que o cliente faz para maximizar a continuidade

- Reproduz por um elemento `<audio>` único com `playsInline` e
  `autoplay`; o áudio WebRTC é anexado a ele e **não** é pausado quando a aba
  fica oculta.
- Não usa `AudioContext` para a saída de som (o `AudioContext`/`AnalyserNode` é
  usado apenas para medir o VU local). Isso evita a suspensão de contexto de
  áudio que alguns navegadores aplicam a abas em segundo plano.
- **Media Session**: quando disponível (`navigator.mediaSession`), publica o
  nome da estação e expõe ações de reproduzir/pausar/parar nos controles de
  mídia do sistema (notificação, tela de bloqueio, teclas de mídia, central de
  controle). Pausar pelo controle de mídia pausa o player localmente sem
  encerrar a sessão (o botão principal do player volta a aparecer).
- **Watchdog e reconexão**: se o WebSocket ou o WebRTC cair, o cliente tenta
  reconectar com espera crescente (0,8 s × 1,7^n, teto de 8 s); queda de rede, pausa da
  transmissão e reinício do servidor se recuperam sozinhos. Se a página ficar
  congelada pelo sistema, a recuperação só acontece quando ela voltar a
  executar.
- **Instalação como PWA** (quando o navegador oferece `beforeinstallprompt`):
  botão *Instalar app* na seção “Ouvindo em segundo plano”. O service worker
  guarda apenas o shell (HTML/CSS/JS/ícones) para a página abrir offline com o
  aviso “transmissor inacessível”; **o áudio ao vivo nunca é armazenado em
  cache**.
- **Manter tela ligada** (Screen Wake Lock): o interruptor só aparece se
  `navigator.wakeLock` existir. Enquanto ativo, pede ao sistema para não
  bloquear a tela; o bloqueio é liberado ao pausar/sair e readquirido quando a
  página volta a ficar visível.

## Limitação importante: contexto seguro (HTTP na LAN)

Service Worker (e portanto o cache offline e o convite de instalação do PWA) e
Screen Wake Lock são recursos que os navegadores só habilitam em **contexto
seguro**: `https://` ou `http://localhost`/`http://127.0.0.1`.

O Audio Network Stream serve a página do cliente em **HTTP na rede local**
(`http://192.168.x.x:8765`). Por isso, no celular:

- o áudio por WebRTC funciona normalmente (não exige contexto seguro);
- a Media Session e o botão principal funcionam;
- o **service worker não será registrado**, o cache offline não é usado e o
  botão *Instalar app* normalmente **não aparece** (o navegador pode oferecer
  “Adicionar à tela de início” como atalho comum, que apenas abre a página no
  navegador);
- o **Wake Lock normalmente não estará disponível**, então o interruptor
  *Manter tela ligada* fica oculto (o código verifica o suporte antes de
  mostrar).

O aplicativo não configura HTTPS local nesta versão (seria necessário um
certificado confiável no aparelho ou uma exceção manual no navegador). Se você
precisa de PWA instalável com service worker ou Wake Lock em celulares, sirva o
transmissor atrás de um proxy HTTPS confiável na sua rede — isso não é fornecido
nem testado por padrão.

No computador, acessando `http://localhost:8765`, o contexto é seguro e o
service worker é registrado; o teste de interface automatizado usa
`127.0.0.1` por esse motivo.

## O que foi realmente verificado (e o que não foi)

**Verificado automaticamente** (`pytest -m browser`, Google Chrome 159
headless no Linux, página em `http://127.0.0.1`):

- o elemento `<audio>` recebe uma faixa WebRTC `live`, fica com `paused=false`
  e `muted=false`;
- o VU local e as métricas reais são atualizados;
- pausar/retomar a transmissão, desconectar pelo painel, senha e reconexão
  funcionam na interface real;
- a página é responsiva em 390 px de largura.

**Não verificado neste projeto**:

- reprodução com a tela bloqueada em Android ou iOS;
- reprodução em aparelhos físicos (o teste usa Chrome desktop);
- instalação como PWA e funcionamento offline em um dispositivo real;
- comportamento após horas em segundo plano ou com economia de bateria ativa;
- Wake Lock em dispositivo móvel real.

Portanto, trate a reprodução em segundo plano em celulares como
**melhor esforço dependente do navegador**, e não como garantia do produto.

## Recomendações práticas para ouvintes

1. **Computador** é a forma mais confiável de ouvir sem interrupções: mantenha
   a aba aberta e o computador ligado (evite suspensão).
2. **Android**: use Chrome ou Firefox atualizados; mantenha o player em
   primeiro plano quando possível; se o som parar com a tela apagada, permita
   que o navegador rode em segundo plano e desative a otimização de bateria
   para ele nas configurações do aparelho.
3. **iPhone/iPad**: mantenha a tela ligada e o player em primeiro plano; se o
   sistema interromper ao bloquear a tela, toque em *Ouvir*/**Retomar** ao
   voltar. O botão “Manter tela ligada” só existe onde o navegador oferece Wake
   Lock (normalmente não em HTTP na LAN).
4. **Se o som sumir sem erro visível**: traga o navegador para o primeiro plano;
   o cliente detecta a interrupção e tenta retomar. Se ficar em “Pausada” ou
   “Pronto para ouvir”, toque no botão principal.
5. **Rede**: o aparelho precisa continuar na mesma rede local do transmissor; ao
   trocar de Wi-Fi ou sair do alcance, o player reconecta quando a rede volta.
