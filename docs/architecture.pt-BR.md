# Arquitetura

*[English](architecture.md)*

```text
src/simple_phone/
  _native/      binding SWIG do PJSUA2 (gerado por scripts/build_pjsip.sh, compilado pelo setup.py)
  core/         PJSUA2 numa thread: Engine, Endpoint, Account, Call, AMD, parser do trace SIP
  events.py     eventos tipados: CallEvents e PhoneEvents
  models.py     Settings, Limits, Timeouts, erros, Report/Stats/Amd
  phone.py      AsyncPhone e o hub que leva os eventos do core às contas e chamadas
  call.py       Call: ações, esperas, streams
  sync.py       Phone: o AsyncPhone sem await, num loop em thread própria
  media.py      frames de áudio, streams, STT/TTS (Whisper, Piper)
  cli.py        o comando simple-phone
```

Cada camada só importa as de baixo: o `core` não conhece asyncio, e `phone.py` e `call.py` não conhecem a CLI.

## Threads

O PJSUA2 roda com `mainThreadOnly`. Uma thread do engine (`core/engine.py`) cria a biblioteca, roda `libHandleEvents()` e executa todos os comandos. Nenhuma outra thread chama o PJSUA2.

- **Comandos:** `engine.submit(funcao, *args)` devolve um `Future`. O `AsyncPhone._run` o adapta ao asyncio, e `pj.Error` vira `PhoneError`.
- **Eventos:** o core monta eventos tipados (`events.py`) e os entrega aos listeners do engine, na thread do engine. O hub (`_Hub` em `phone.py`) passa cada evento ao event loop com `call_soon_threadsafe`.
- **Callbacks de mídia** (`onFrameReceived`, `onFrameRequested`) rodam numa thread do PJMEDIA. Só mexem em buffers Python, nunca no PJSUA2, e nunca deixam exceção subir para o C++.

## Roteamento

Todo evento traz `account_id`, `ref` (o id da chamada) e `call_id` (o Call-ID do SIP). O hub:

- Acha o `AsyncPhone` pelo `account_id` e a `Call` pela `ref`. Depois preenche `event.phone` e `event.call` com `dataclasses.replace`.
- Registra a `Call` de saída (`acquire`) antes de o core discar, para que os primeiros eventos já tenham destino.
- Guarda as mensagens SIP de um INVITE recebido (`early`) até o PJSUA criar a chamada.
- Guarda as últimas 100 chamadas encerradas (`ended`) para o BYE e o 200 que são logados depois do DISCONNECTED.

O trace SIP vem do log do PJSIP (nível 4). O `LogWriter` interpreta cada mensagem (`core/sip.py`), e `Endpoint.sip_identity` decide a que conta e chamada ela pertence. O mesmo parser lê o estado de BLF dos NOTIFY de dialog-event, porque o PJSUA2 não expõe o dialog-info.

O PJSUA só manda o REGISTER para o `registrarUri`; o resto vai para onde a URI diz. Por isso uma conta sem `proxy` ganha uma rota para `server:port;transport` (`Config.route`), com o `hide` do PJSIP: ele segue a rota e não a escreve na mensagem. O PJSUA aplica a rota a tudo o que a conta envia, então o `Endpoint.set_route()` a põe de lado para um pedido a outro host ou outra porta: o `routed()` a traz de volta logo depois, ou o `poll()`, quando quem pediu foi um callback. A chamada guarda a própria cópia da rota, que o `Call.onCallRedirected` tira quando um 3xx aponta para outro lugar. Depois que uma assinatura termina, o PJSUA assina de novo por conta própria, pela rota da conta. Para outro host ou outra porta, o `core/renewals.py` lê o prazo no log dele, manda o PJSUA parar de acompanhar e volta a acompanhar nesse prazo, direto para lá.

O PJSUA só avisa um PUBLISH recusado numa linha do log, sem dizer a conta. O `core/publishing.py` compara as sessões de publicação das contas (`publishSession`, em `packaging/pjsua2_extra.i`) antes e depois dessa linha: a conta que perdeu a sessão é a recusada. Depois de cada `libHandleEvents()` ele também procura sessões novas, para enviar a presença offline, que o PJSUA não envia.

Com `Settings.capture_rtp`, o `Call.onCreateMediaTransport` põe um transporte de mídia nosso (`RtpCapture`, em `packaging/pjsua2_extra.i`) entre o fluxo e o do PJSIP. Ele copia cada pacote em C++, sem o GIL, e a thread do motor recolhe as cópias a cada `stats_interval`. O PJSUA cria o SRTP antes de nos chamar, então as cópias não estão cifradas.

## Ciclo de vida dos objetos

Quebrar qualquer uma destas regras derruba o processo:

- **O objeto PJSUA2 de uma chamada** é liberado dentro do callback DISCONNECTED (`Endpoint.finish`). Liberá-lo depois faz o `~Call` limpar o slot que uma chamada nova pode já estar usando. A API nunca guarda objetos nativos: `Call._do` busca a chamada do core pela `ref`, na thread do engine.
- **REFER e Replaces** precisam de um novo objeto `Call` para a chamada nova (`Endpoint.child_call`). Sem isso, duas chamadas dividem um objeto, e apagá-lo deixa um ponteiro solto.
- **Ports e buddies com código Python** são apagados explicitamente (`destroy_native`) enquanto o objeto Python existe. Um port pode estar dentro de um callback de mídia. O `Account.shutdown()` apagaria o `Buddy` uma segunda vez.
- **`info = call.getInfo()`** precisa ficar numa variável enquanto `info.media` é usado.

## Build

O `scripts/build_pjsip.sh` compila o PJSIP 2.18 como bibliotecas estáticas PIC, com os limites de `packaging/config_site.h` (128 chamadas, 64 contas, players, gravadores e buddies), sem vídeo, com um OpenSSL estático para o TLS (o Windows usa o Schannel, dele mesmo). Depois gera o wrapper SWIG em `_native/`. O `setup.py` compila esse wrapper e o linka às bibliotecas estáticas, então o wheel só precisa da `libasound.so.2` do sistema.
