# API Python

*[English](api.md)*

```python
from simple_phone import AsyncPhone, Call, Phone, Settings, Limits, Timeouts
from simple_phone import PhoneError, CallFailed, WaitTimeout, RegistrationFailed
```

`AsyncPhone` é uma conta SIP. `Phone` tem os mesmos métodos sem `await`, num loop em thread própria. Uma `Call` vem de `phone.dial()`, `phone.call()`, `phone.incoming()`, de um evento `Incoming` ou de um evento `Transferred`.

## Um telefone

```python
phone = AsyncPhone(server="pbx.example.com", user="1001", password="...")
async with phone:  # inicia o PJSIP e registra; levanta RegistrationFailed
    ...  # ao sair do bloco: desliga as chamadas, desregistra e para
```

Os argumentos nomeados são os campos de `Settings`. Também dá para passar um objeto `Settings`, ou carregar um arquivo JSON ou TOML com os mesmos campos:

```python
phone = AsyncPhone(Settings(server="pbx.example.com", user="1001"), password="...")
phone = AsyncPhone.from_profile("conta.json")  # senha em $SIP_PASSWORD
```

As configurações mais usadas:

| Campo | Significado | Padrão |
|---|---|---|
| `server`, `user` | Registrador e ramal | obrigatórios |
| `port`, `domain`, `proxy`, `auth_user` | Porta do `server`, domínio da identidade, proxy de saída, login Digest. Chamadas, mensagens e assinaturas vão para `server:port` pelo `transport`, como o REGISTER, ou pelo `proxy`. Uma URI com outro host ou outra porta vai direto para lá, a não ser que haja um `proxy` | 5060, `server`, nenhum, `user` |
| `register` | Envia REGISTER. `False` para trunk, ou para chamadas entre contas locais | `True` |
| `transport` | `udp`, `tcp`, `tls`, para cada conta. Veja [TLS](#tls) | `udp` |
| `tls_ca_file`, `tls_verify`, `tls_cert_file`, `tls_key_file` | Quem assina o certificado do servidor; se ele é conferido; o certificado e a chave que apresentamos (PEM) | os do sistema, `True`, nenhum |
| `local_port`, `rtp_port`, `rtp_range` | Porta SIP local; primeira porta RTP e quantas vêm depois. Uma chamada usa duas, então 100 dá cerca de 50 chamadas numa conta | 5070, 40000, 100 |
| `media`, `wav`, `wav_loop` | O que a chamada envia: `silent`, `echo`, `wav`, `mic` | `silent` |
| `speaker`, `record`, `record_mix` | Toca o áudio recebido; grava a chamada em WAV, com o áudio recebido (`received`), os dois lados misturados (`both`) ou `stereo` (esquerda recebido, direita enviado) | desligados, `received` |
| `codec` | `auto` (PCMA, PCMU), ou nomes como `G722,PCMU`, em ordem de preferência. Cada conta oferece e aceita só os dela | `auto` |
| `amd` | Classifica quem atende as chamadas feitas | `True` |
| `amd_initial_silence_ms`, `amd_greeting_ms`, `amd_after_greeting_silence_ms`, `amd_total_ms`, `amd_voice_rms`, `amd_max_words` | Limites do AMD; veja [docs/cli.pt-BR.md](cli.pt-BR.md#quem-atendeu-amd) | 2500, 2000, 800, 5000, 400, 6 |
| `srtp`, `ice`, `stun_servers`, `public_address` | Segurança da mídia e NAT | desligados |
| `prack`, `session_timer` | 100rel e RFC 4028: `off`, `optional`, ... | `off` |
| `text`, `mwi` | Oferece texto em tempo real; assina o estado da caixa postal | `False` |
| `publish` | Envia ao servidor, com PUBLISH (RFC 3903), o que `set_presence()` diz, depois que a conta registra, e de novo quando ela volta a registrar. Vai para onde vão as chamadas. Sem ele, só vê quem assina direto nesta conta | `False` |
| `follow_redirects`, `accept_transfers` | Segue um 3xx; aceita um REFER | `False`, `True` |
| `compact_headers` | Envia os nomes de header na forma compacta (`i:`, `f:`, `v:`...). Vale para todas as contas do processo | `False` |
| `user_agent` | Header `User-Agent` em toda requisição (REGISTER, INVITE...). Vale para todas as contas do processo | nenhum: o PJSUA2 não envia `User-Agent` |
| `display_name` | Nome no `From` e no `Contact`: `"Nome" <sip:...>` | nenhum |
| `register_expires`, `register_retry`, `register_headers` | `Expires` pedido no REGISTER; segundos até tentar de novo um que falhou (0: nunca); headers acrescentados só ao REGISTER | 300, 300, nenhum |
| `keepalive`, `contact_rewrite`, `via_rewrite`, `sdp_nat_rewrite` | Keep-alive UDP para o registrar, em segundos (0: desligado); reescreve Contact, Via e o endereço do SDP com o que o registrar viu. Desligue as reescritas para ver o que um SBC faz sem elas | 15, `True`, `True`, `False` |
| `session_expires` | `Session-Expires` em segundos, com `session_timer` ligado: 0 ou pelo menos 90 | 0 (os 1800 do PJSUA) |
| `hold_type` | `rfc3264` (`a=sendonly`) ou `rfc2543` (`c=0.0.0.0`, para PBX antigos) | `rfc3264` |
| `rtcp_mux`, `rtcp_xr` | RTP e RTCP na mesma porta (RFC 5761); envia métricas VoIP RTCP-XR (RFC 3611), lidas de volta em `streams` | `False` |
| `capture_rtp` | Guarda uma cópia de cada pacote RTP e RTCP da chamada, em `call.rtp`: veja [Evidências](#evidências) | `False` |
| `qos` | Marcas DSCP: SIP como sinalização (CS3), RTP como voz (EF). Vale para o processo todo | `False` |
| `ptime`, `vad` | Milissegundos de áudio por pacote RTP (0: os 20 do codec); supressão de silêncio. Vale para o processo todo | 0, `False` |
| `jb_init_ms`, `jb_max_ms` | Atraso inicial e máximo do jitter buffer (-1: o do PJSUA). Vale para o processo todo | -1 |
| `rx_drop_pct`, `tx_drop_pct` | Descarta essa porcentagem do RTP recebido ou enviado: perda de pacotes sem `netem`. Vale para o processo todo | 0 |
| `sip_t1_ms`, `sip_t2_ms`, `sip_t4_ms`, `sip_timeout_ms` | Timers de transação SIP (RFC 3261) e a espera até uma requisição falhar com 408. Valem para o processo todo | 500, 4000, 5000, 32000 |

`await phone.account(user="1002", password=...)` adiciona outra conta no mesmo endpoint. Ela herda as configurações deste telefone, menos as que você passar, como outro `transport` ou `codec`, e usa a próxima porta SIP livre (5071 depois de 5070) e portas RTP acima das contas já abertas. Um pedido recebido cujo usuário no To ou na Request-URI não casa com nenhuma conta, como um DID que o PBX coloca ali, vai para a conta dona da porta SIP onde chegou; com uma porta só, iria sempre para a primeira conta. Libere no firewall a porta de cada conta. Também aceita o caminho de um perfil JSON ou TOML ou um `Settings`. Com `register=False`, duas contas ligam uma para a outra em `phone.uri`, sem servidor. `async with await phone.account(...) as conta:` fecha a conta depois do bloco, e `await conta.close()` faz o mesmo à mão. Fechar remove só aquela conta: as chamadas dela terminam, ela cancela o registro e a porta SIP fica livre de novo, enquanto as outras contas e as chamadas delas continuam. Depois de cancelar um registro ou de uma chamada, o PJSIP segura a porta por uns 5 s; uma conta aberta nela nesse meio-tempo usa a seguinte, que está em `conta.settings.local_port`. `phone.account()` com a id de uma conta que ainda está fechando espera esse fechamento e depois a abre de novo. O primeiro telefone fecha tudo.

Uma aplicação em que as contas entram e saem abre o telefone sem `server` e `user`. Ele então não é conta nenhuma, só o PJSIP e as configurações que todas as contas dividem (nível de log, STUN, cancelador de eco, dispositivos, veja a última linha da tabela abaixo), e qualquer conta fecha e abre de novo sem afetar as outras:

```python
async with AsyncPhone(stun_servers=("stun.example.com",)) as phone:
    sales = await phone.account(server="pbx.example.com", user="1001", password="...")
    trunk = await phone.account(server="10.0.0.5", user="2001", password="...")
    await sales.close()  # as chamadas do tronco continuam
    sales = await phone.account(server="pbx.example.com", user="1005", password="...")
```

Chamadas, `register()`, presença e requisições são das contas; nesse telefone elas levantam `PhoneError`. `play()`, `configure()` dos dispositivos, `devices()`, `capabilities()` e `nat_type()` são dele.

`Limits(max_calls=4, calls_per_second=None)` dita o ritmo das chamadas feitas: `dial()` espera uma vaga e levanta `PoolTimeout` depois de `Timeouts.pool` segundos. Eles contam juntas as chamadas de todas as contas. `phone.account(..., limits=Limits(max_calls=2))` dá àquela conta vagas e ritmo próprios, dentro dos do telefone, para um tronco que aceita duas chamadas. `Timeouts(register=30, setup=30, pool=30, request=10)` define as esperas padrão.

### Quando uma configuração passa a valer

Alterar `phone.settings` na mão não muda nada. Cada configuração é lida em um de quatro momentos:

| Quando | Configurações | Como mudar |
|---|---|---|
| Durante a chamada | `media`, `wav`, `wav_loop` | `await call.send(media, wav, loop=...)` |
| | `speaker` | `await call.speaker(True)` |
| | `record`, `record_mix` | `await call.record(path, mix=...)` |
| | `capture_device`, `playback_device` | `await phone.configure(playback_device=...)`: na hora, para todas as contas |
| | `amd_initial_silence_ms`, `amd_greeting_ms`, `amd_after_greeting_silence_ms`, `amd_total_ms`, `amd_voice_rms`, `amd_max_words` | `await call.amd(amd_greeting_ms=...)`, para as decisões que ainda faltam |
| A partir da próxima chamada | As de cima, mais `codec`, `amd`, `text`, `follow_redirects`, `accept_transfers`, `capture_rtp` | `await phone.configure(media="echo", ...)`, para aquela conta. Uma chamada tocando também aceita `media`, `wav`, `speaker`, `record` e `record_mix` em `call.answer(...)` |
| Quando a conta abre | `server`, `user`, `port`, `auth_user`, `domain`, `proxy`, `account_id`, `display_name`, `register`, `auto_register`, `register_expires`, `register_retry`, `register_headers`, `transport`, `bind_address`, `public_address`, `tls_ca_file`, `tls_verify`, `tls_cert_file`, `tls_key_file`, `local_port`, `rtp_port`, `rtp_range`, `keepalive`, `contact_rewrite`, `via_rewrite`, `sdp_nat_rewrite`, `ice`, `turn_server`, `turn_user`, `turn_password`, `srtp`, `rtcp_mux`, `rtcp_xr`, `prack`, `session_timer`, `session_expires`, `hold_type`, `mwi`, `publish` | `await account.close()` e depois `await phone.account(...)` com os valores novos. As chamadas dela terminam; as outras contas continuam. A conta do próprio telefone pede que ele seja aberto de novo, a não ser que tenha aberto sem conta. `register()` e `unregister()` funcionam a qualquer momento |
| Quando o telefone abre | `stun_servers`, `qos`, `ec_tail`, `ptime`, `vad`, `jb_init_ms`, `jb_max_ms`, `rx_drop_pct`, `tx_drop_pct`, `sip_t1_ms`, `sip_t2_ms`, `sip_t4_ms`, `sip_timeout_ms`, `compact_headers`, `user_agent`, `log_level`, `stats_interval`, `max_calls` | Saia do bloco `async with` e abra o telefone de novo: todas as chamadas e contas terminam. Elas pertencem ao processo, então todas as contas usam os valores do primeiro telefone, e uma conta que peça outro valor é recusada |

### TLS

```python
phone = AsyncPhone(server="pbx.example.com", port=5061, user="1001", transport="tls")
async with phone:
    lab = await phone.account(server="10.0.0.5", user="2001")  # tls também
    udp = await phone.account(user="3001", port=5060, transport="udp")
```

TLS 1.2 ou 1.3. O certificado do servidor precisa bater com `server` e vir de uma autoridade em que a máquina confia; senão a chamada ou o REGISTER falha com 503 e `PJSIP_TLS_ECERTVERIF`. Para um PBX que assina o próprio certificado, passe esse certificado em `tls_ca_file`. `tls_verify=False` aceita qualquer certificado, então quem estiver no meio do caminho consegue ler as chamadas: só em laboratório.

`srtp="mandatory"` exige TLS, porque as chaves vão no SDP. `tls_cert_file` e `tls_key_file` servem para um servidor que pede certificado do cliente, e para chamadas que chegam direto neste telefone.

No Windows, o TLS é o do próprio sistema: ele confere na loja de certificados do Windows, então instale ali o certificado do PBX. As três configurações de arquivo levantam `ValueError`.

Uma conta envia tudo pelo transporte dela. Discar para um endereço que pede outro (`;transport=tcp` numa conta UDP) levanta `TransportError`.

## Chamadas

```python
async with phone.call("1002", headers={"X-Teste": "1"}) as call:
    ...  # atendida aqui; desligada quando o bloco termina
```

`phone.call()` levanta `CallFailed` quando a chamada não é atendida. A exceção traz `code` e `reason` (486, 404...). Para conduzir cada passo:

```python
call = await phone.dial("1002")  # volta enquanto toca
await call.answered(timeout=30)  # ou CallFailed, ou WaitTimeout
report = await call.hangup()
```

`dial()`, `call()` e `dial_all()` aceitam `codec=`, só para aquela chamada, no lugar de `Settings.codec`: `await phone.dial("1002", codec="G722,PCMA")`. Um nome que esta compilação não tem levanta `ValueError` antes do INVITE.

As chamadas recebidas chegam como eventos, ou uma por vez:

```python
call = await phone.incoming(timeout=60)
await call.answer(media="echo")  # ou call.reject(486)
```

Uma transferência abre uma chamada nova nos telefones que ela move: quem recebeu o REFER disca para o destino, e o destino recebe uma chamada que substitui a que ele tinha. Cada uma chega como `AsyncPhone.Transferred`, com a `call` nova e a `origin` de onde ela veio:

```python
@phone.on(AsyncPhone.Transferred)
async def moved(event):
    print(event.origin, "->", event.call, event.call.incoming)
```

A recebida já está atendida: não chame `answer()` nela.

`await phone.dial_all(destinos, handler)` disca vários destinos dentro dos `Limits`, roda `await handler(call)` em cada um e devolve `[(destino, resultado)]`. O resultado de um destino que falha é a exceção.

O que uma chamada faz:

| Método | O que faz |
|---|---|
| `answer(code=200, **media)` | Atende. `answer(183)` inicia early media. `media="echo"`, `record="in.wav"` valem para esta chamada |
| `reject(code=486)`, `hangup()` | Recusa; desliga e devolve o relatório |
| `dtmf(digits, method="rfc4733")` | Envia DTMF. Métodos: `rfc4733`, `info`, `inband`. Retorna na hora; os dígitos saem um depois do outro, e desligar descarta os que faltam. Uma espera de qualquer lado também descarta os `rfc4733`; os `inband` esperam ela acabar. Os eventos RTP entram no lugar do áudio, então os dígitos `rfc4733` e `inband` esperam uns pelos outros; um que esperou e depois é recusado chega como `AsyncPhone.Warning` |
| `gather(length=None, timeout=5, finish_on="#")` | Coleta o DTMF recebido |
| `hold()`, `unhold()` | Voltam quando o re-INVITE é respondido. Esperam outro que esteja em andamento e, quando as duas pontas enviam um ao mesmo tempo (491), tentam de novo depois de até 4 s |
| `transfer(target)`, `attended_transfer(outra)` | REFER; o andamento chega como `Call.TransferStatus` |
| `conference(outra)` | Mistura o áudio de duas chamadas |
| `mute()`, `gain(microphone, speaker)` | Níveis |
| `levels()` | Nível do áudio agora, de 0 a 100: `rx` vindo do outro lado, `tx` enviado a ele. Consulte em loop para um VU meter |
| `request(method, body)`, `message(text)`, `update()` | INFO, MESSAGE e UPDATE dentro do diálogo |
| `send_text(text)` | Texto em tempo real (RFC 4103); exige `Settings(text=True)` nos dois lados |
| `amd(timeout=10, settle=0, transcribe=0, **limits)` | Quem atendeu: `human`, `machine`, `voicemail`, `sit`, `silence`, `unsure`, `ivr`. `settle` continua ouvindo por uma decisão posterior (bipe, SIT, ou voz depois de `silence`). `transcribe=8` também julga 8 s de palavras com o STT do telefone (desligado por padrão: custa caro). `limits` são campos `amd_*` só para esta chamada |
| `dump()` | O dump em texto que o PJSUA faz da chamada |

O que uma chamada sabe:

| Atributo | Conteúdo |
|---|---|
| `state`, `code`, `reason` | Estado atual (`CALLING`, `EARLY`, `CONFIRMED`, `DISCONNECTED`...) e último status SIP |
| `trace`, `trace.flow()` | Todas as mensagens SIP; `['INVITE', '100', '180', '200', 'ACK', ...]` |
| `rtp` | Os pacotes RTP e RTCP até agora, com `capture_rtp` |
| `trace.ladder()`, `trace.text()`, `trace.save(path)` | Uma linha por mensagem; as mensagens completas; um arquivo com isso. Veja [Evidências](#evidências) |
| `history`, `response` | As respostas ao nosso INVITE; a final |
| `report` | Depois da chamada: `answered`, `code`, `connected_seconds`, `pdd_seconds`, `ended_by`, `end_reason`, `mos`, `stats`, `amd`, e tudo em `raw`. Veja [O relatório](#o-relatório) |
| `duration` | Segundos conectada até agora |
| `dtmf_sent`, `dtmf_received`, `text_received`, `transcript` | O que chegou |
| `timeline` | Todos os eventos da chamada, em ordem |

## Eventos

Os eventos são dataclasses com `at`, `phone` e `call`. Três formas de usar:

```python
@phone.on(Call.Dtmf, digit="#")  # um handler, com filtro opcional
async def fim(event):
    await event.call.hangup()


async for event in call.events(Call.Sip):  # um fluxo (também phone.events())
    print(event.message.first_line)

event = await call.wait_for(Call.Sip, lambda e: e.message.code == 183, timeout=10)
```

`wait_for` levanta `CallFailed` se a chamada terminar antes e `WaitTimeout` se o tempo acabar. Os handlers podem ser funções comuns ou `async def`; uma exceção num deles é logada e guardada em `phone.errors`.

| Evento de chamada | Campos |
|---|---|
| `Call.StateChanged` | `state`, `code`, `reason` |
| `Call.Answered`, `Call.Ended` | `Ended.report` |
| `Call.Sip` | `message`: `method`, `code`, `headers`, `raw`, `direction` |
| `Call.Rtp` | Com `capture_rtp`: `packets`, os pacotes desde o último evento. A cada `stats_interval`, e mais uma vez no fim |
| `Call.Dtmf` | Um dígito recebido, quando começa: `digit`, `method` (`rfc4733` ou `info`; tons dentro do áudio não são detectados) |
| `Call.DtmfEnded` | O mesmo dígito, quando termina: `digit`, `method`, `duration_ms` (`None` quando o outro lado não diz ou o fim se perdeu) |
| `Call.DtmfSent` | Cada dígito enviado, quando começa a sair: `digit`, `method`, `duration_ms` |
| `Call.Stats` | `stats`: `codec`, `rx_packets`, `rx_loss_percent`, `jitter_ms`, `rtt_ms`, `mos` |
| `Call.Amd` | `amd.result`, `amd.reason`, `amd.leading_silence_ms` |
| `Call.MediaChanged` | `status`, `held` |
| `Call.Transaction` | `method`, `code`, `reason`, `request_id` de uma requisição dentro do diálogo |
| `Call.TransferStatus`, `Call.TransferRequest` | `code`, `reason`, `final`, `success`; `target`, `accepted` |
| `Call.Redirected`, `Call.Reinvite` | `target`, `followed`; `has_offer` |
| `Call.Message`, `Call.Text` | `body`; `text` |

| Evento do telefone | Campos |
|---|---|
| `AsyncPhone.Incoming` | `call`, `remote_uri` |
| `AsyncPhone.Transferred` | `call` (a chamada que a transferência abriu), `origin` (a chamada de onde ela veio), `incoming` |
| `AsyncPhone.Registration` | `code`, `reason`, `active`, `expires` (segundos concedidos) |
| `AsyncPhone.Sip` | `message`, para REGISTER, OPTIONS e outras fora de chamada |
| `AsyncPhone.Message`, `AsyncPhone.Typing` | `from_uri`, `body`; `from_uri`, `typing` |
| `AsyncPhone.Presence`, `AsyncPhone.DialogState` | `uri`, `online`, `note`, `activity` (`"away"`, `"busy"` ou `None`); `uri`, `state` |
| `AsyncPhone.Mwi` | `waiting`, `body` |
| `AsyncPhone.PublishFailed` | O servidor recusa o `Settings.publish`: `code` (405, 489...), `reason`. Vem uma vez, até um PUBLISH funcionar; cada REGISTER tenta de novo |
| `AsyncPhone.Rejected` | `code`, `reason`, `remote_uri` de um INVITE recusado antes de virar chamada |
| `AsyncPhone.Response`, `AsyncPhone.Nat` | Resultados de `request()` e `nat_type()` |
| `AsyncPhone.DeviceLost` | `direction` (`capture`, `playback`), `reason`: a placa de som falhou; veja [Dispositivos de som](#dispositivos-de-som) |
| `AsyncPhone.Warning`, `AsyncPhone.Log` | `text` |

`Phone.<Nome>` é o mesmo tipo que `AsyncPhone.<Nome>`. Para criar eventos seus, herde de `CallEvent` e chame `call.emit(evento)`.

## Fora de chamada

```python
response = await phone.options("sip:1002@pbx.example.com")  # .code, .reason
await phone.message("1002", "olá")
await phone.request("NOTIFY", "1002", body, headers={"Event": "..."})
```

O PJSUA envia essas requisições sem credenciais, então um PABX que as desafia responde 401.

Cada requisição recebe a própria resposta, associada pelo `request_id`, mesmo com várias do mesmo método em andamento. Uma resposta que chega depois do timeout da sua requisição é descartada; ela não responde a próxima. O mesmo vale para `call.request()`.

```python
await phone.subscribe("1002")  # eventos Presence
await phone.subscribe("1003", dialog=True)  # eventos DialogState (BLF) no lugar
await phone.set_presence(True, "na mesa")
await phone.set_presence(True, activity="busy")  # ou "away"; Presence.activity lá
await phone.typing("1002")

await phone.register()
await phone.unregister()
nat = await phone.nat_type()  # precisa de stun_servers
await phone.ip_changed()  # depois de trocar de rede
await phone.configure(media="echo")  # padrão das próximas chamadas
```

## Mídia

```python
await call.send("echo")  # também "silent", "mic"
await call.send("wav", "aviso.wav", loop=True)
await call.play("bipe.wav")  # por cima do que é enviado; volta ao terminar
await call.record("entrada.wav")  # o que é recebido; record(None) para
await call.record("os-dois.wav", mix="both")  # ou "stereo": recebido | enviado
await call.speaker()  # toca o áudio recebido na placa de som

await phone.play("tecla.wav")  # no alto-falante deste telefone, sem chamada

async with phone.playing("toque.wav", loop=True) as toque:  # toca durante o bloco
    toque.pause()  # guarda o ponto do arquivo
    toque.resume()  # métodos comuns, de qualquer thread
    await call.answered()
# fora do bloco o som já parou, também depois de um erro

async with call.playing("aviso.wav", start=12.5) as aviso:  # a partir de 12,5 s
    segundos = aviso.position()  # o ponto do arquivo agora, com erro de uns 0,1 s

async with call.playing("musica.wav") as musica:  # o mesmo, enviado ao outro lado
    await musica.wait()  # até tocar tudo, ou a chamada acabar

async with phone.recording("mic.wav") as microfone:  # o microfone, sem chamada
    nivel = await microfone.level()  # 0 a 100, para um medidor

async with call.recording("trecho.wav", mix="both"):  # record() para um bloco
    ...  # depois dele o arquivo está completo

async for frame in call.audio():  # áudio recebido: 20 ms, 8 kHz, 16 bits mono
    ...
stream = await call.stream(rate=16000)  # áudio gerado em Python
stream.write(pcm)

async for stats in call.stats():  # estatísticas RTP, uma vez por segundo
    ...
ms = await call.round_trip()  # atraso do áudio, ida e volta, contra um eco
```

Uma espera para o áudio da chamada, e tudo o que estava ligado a ele volta junto: o que a chamada envia, o alto-falante, a gravação, os streams e `call.audio()`. Um som de `call.playing()` espera durante a espera, como se estivesse pausado, e continua do mesmo ponto; o `position()` dele fica parado enquanto isso.

`call.round_trip(timeout=3.0)` diz quantos milissegundos o áudio leva para ir e voltar quando o outro lado o devolve: um ramal de eco do PABX, ou uma conta com `media="echo"`. Ele envia um tom de 0,2 s por cima do que a chamada está enviando e procura esse tom no que chega; um áudio mais alto por cima esconde o tom. O tempo inclui a rede, os jitter buffers das duas pontas e o que o PABX faz com o áudio, o que o `rtt_ms` das estatísticas (só a rede, pelo RTCP) não mostra. Sem eco a tempo, levanta `WaitTimeout`. Espere a saudação do ramal acabar antes de medir.

### Dispositivos de som

`await phone.devices()` lista os dispositivos, e `await phone.configure(capture_device=1, playback_device=2)` escolhe pelo `id`. Há uma placa de som por processo, então a escolha vale para todas as contas e na hora: as chamadas em andamento passam para o novo dispositivo e o RTP delas não para. Um dispositivo que não existe ou não abre levanta um erro, e o antigo continua.

`phone.recording(path)` grava o `capture_device` em um WAV (16 kHz, mono) sem chamada. Se a placa não abre, levanta `DeviceError` e não mexe no arquivo.

Quando a placa falha durante uma chamada (um headset USB é desconectado), o telefone emite `AsyncPhone.DeviceLost` na primeira conta e segue sem ela: as chamadas continuam, enviam silêncio no lugar do microfone, e as gravações seguem. Nada é reaberto sozinho. Chame `devices()` para ver a lista nova (os ids podem mudar) e `configure()` para escolher de novo. O PJSIP avisa a falha no Linux (ALSA), no macOS e no Windows (WMME).

### O relatório

`call.report`, depois da chamada:

| Campo | O quê |
|---|---|
| `answered`, `code`, `reason` | Se foi atendida; o último status SIP |
| `pdd_seconds` | Post-dial delay: do INVITE ao primeiro toque (ou ao atendimento, se não tocou). `None` em chamadas recebidas e quando nada tocou |
| `answer_time_seconds`, `connected_seconds` | Do INVITE ao atendimento; do atendimento ao fim |
| `ended_by` | `local`, `remote`, ou `network` quando não foi ninguém |
| `end_reason` | `hangup`, `cancelled` (quem ligou desistiu antes do atendimento), `rejected`, `timeout` (sem resposta), `transport` (não deu para enviar) |
| `end_cause` | O cabeçalho `Reason` do outro lado, por exemplo `Q.850;cause=16`, ou `None` |
| `mos`, `stats`, `amd` | Qualidade, contadores RTP, quem atendeu |

`report.stats.metrics` dá a cada medida um `value`, uma `unit` e um `source`: `local` foi medido aqui, `remote` é o que o outro lado diz no RTCP dele (perda e jitter do que enviamos). `value` igual a `None` significa sem amostra, nunca zero. `report.to_json()` escreve tudo isso, com o `raw`; `report.to_dict()` devolve o mesmo como valores simples.

### Evidências

```python
print(call.trace.ladder())  # 0.021  <--  180 Ringing · INVITE  UDP 10.0.0.1:5060
call.trace.save("chamada.txt")  # a escada, depois cada mensagem completa
call.trace.save("chamada.pcapng")  # para o Wireshark
call.trace.save("tudo.pcapng", rtp=call.rtp)  # com o áudio (capture_rtp=True)
```

Os dois arquivos saem sem senhas e chaves: respostas Digest, credenciais Basic e Bearer, senhas em URIs, chaves SRTP e a senha do ICE. Números, nomes, endereços e corpos de mensagem ficam, então revise um arquivo antes de compartilhar. `save(path, redact_secrets=False)` mantém tudo. `redact(texto)` limpa uma mensagem.

A captura é reconstruída a partir do log do PJSIP, não tirada da rede, e diz isso no cabeçalho: os horários são os do log, cada mensagem vira um pacote UDP mesmo quando foi por TCP ou TLS, e uma mensagem acima de 4000 bytes sai cortada. Use `tcpdump` quando precisar provar o que passou na rede.

Com `Settings(capture_rtp=True)`, ou `await phone.configure(capture_rtp=True)` para as próximas chamadas, `call.rtp` lista os pacotes RTP e RTCP como `RtpPacket`: `at`, `direction` (`TX`, `RX`), `kind` (`RTP`, `RTCP`), `source`, `target` (`host:porta`) e `data`, o pacote a partir do cabeçalho RTP. Eles são copiados quando passam pelo transporte de mídia do PJSIP, então:

- Com SRTP eles já estão decifrados, e `trace.save(rtp=...)` grava o áudio da chamada em claro. O Wireshark ainda os chama de SRTP, porque o SDP diz isso.
- Um dígito enviado como `rfc4733` ou `inband` está neles. `redact_secrets` limpa só as mensagens SIP.
- O que `tx_drop_pct` descarta aparece como enviado, e o que `rx_drop_pct` descarta não aparece.
- Eles ficam na memória com a chamada, alguns megabytes por minuto. Para gravá-los em outro lugar conforme chegam, pegue-os de `Call.Rtp`.

O trace pode crescer por um instante depois que a chamada acabou. O PJSIP encerra na hora a chamada que você desliga e troca as últimas mensagens depois: um `hangup()` que vem antes do `100 Trying` devolve o relatório primeiro, e o `CANCEL`, o `200` dele, o `487` e o `ACK` chegam ao `call.trace` alguns milissegundos mais tarde. Espere um instante (`await asyncio.sleep(0.2)`) antes de salvar o trace de uma chamada que você acabou de desligar.

### Detalhes dos streams

O `report.raw` guarda o resto. `dtmf_received` lista cada dígito com `method` e `duration_ms` (`None` quando o fim de um dígito RFC 4733 se perdeu), e `dtmf_sent` lista do mesmo jeito os que saíram. `remote_offerer`, `connect_duration_ms` e `total_duration_ms` vêm do PJSUA. Cada entrada de `streams` tem, além dos contadores de `stats`:

| Campos | O quê |
|---|---|
| `ssrc`, `peer_ssrc`, `peer_cname` | Nosso SSRC RTP, o do outro lado visto no RTP dele, o CNAME do RTCP dele (depois do primeiro relatório RTCP) |
| `tx_pt`, `rx_pt`, `tx_dtmf_pt`, `rx_dtmf_pt` | Payload types negociados; `-1` sem telephone-event |
| `direction`, `ptime_ms`, `vad`, `plc`, `cng` | Direção do SDP e configuração do codec |
| `remote_rtp`, `remote_rtcp`, `source_rtp`, `source_rtcp`, `local_rtp` | Endereços do SDP, de onde os pacotes chegam de fato, e os nossos |
| `rx`, `tx` | Pacotes, perdas, duplicados, fora de ordem, jitter, `loss_period_ms` (mín/médio/máx/último) |
| `rx_ipdv_ms`, `rx_raw_jitter_ms`, `rtt_ms` | Variação de atraso entre pacotes, jitter sem suavização, ida e volta do RTCP |
| `jitter_buffer` | Atraso (`min`/`avg`/`max`/`dev_delay_ms`), prefetch, burst e quadros `lost`, `discarded`, `empty` |
| `xr`, `peer_xr` | Com `rtcp_xr`: as métricas VoIP RTCP-XR que medimos e enviamos, e as que o outro lado reportou sobre o nosso áudio (`loss_pct`, `discard_pct`, densidade de burst e gap, `rtt_ms`, `end_system_delay_ms`, jitter buffer, e fator R e MOS quando quem envia os preenche). `None` antes do primeiro relatório, que o PJSIP envia entre 10 e 25 s depois do início da chamada |

Áudio de teste, em PCM 16 bits mono a 8 kHz. `noise()` é tão alto quanto a fala, mas não tem tom, então o AMD e o `listen()` o tomam por alguém falando:

```python
from simple_phone.media import noise, save_wav, silence, tone

pcm = tone(1000, 0.5) + silence(0.2) + noise(2)
await call.send("wav", save_wav("teste.wav", pcm))
```

Com motores de voz:

```python
from simple_phone.media import PiperTTS, WhisperSTT

phone = AsyncPhone(
    ..., tts=PiperTTS("pt_BR-faber-medium"), stt=WhisperSTT("base", language="pt")
)
await call.say(
    "Para segunda via, digite 1.", interrupt=True
)  # para quando o outro lado fala
texto = await call.listen(timeout=10)  # a próxima frase ouvida
```

Qualquer objeto com `async transcribe(pcm, rate)` serve de STT, e qualquer objeto com `synthesize(text)` que gere `AudioFrame`s serve de TTS.

## Capacidades e erros

```python
found = await phone.capabilities()
found.tls, found.srtp, found.video  # o que esta compilação do PJSIP tem
found.transports  # ("udp", "tcp"), mais "tls" quando a compilação tem
found.codecs  # ("PCMU/8000/1", "PCMA/8000/1", ...), em ordem de prioridade
found.max_calls, found.max_accounts  # limites de um processo
found.version, found.pjsip_version, found.platform
```

Pergunte antes de oferecer uma escolha: as wheels publicadas não têm vídeo, os codecs mudam conforme a plataforma, e uma compilação sua pode não ter TLS.

Todo erro da biblioteca é um `PhoneError`. Capture a subclasse, ou compare `error.kind`, um nome estável; não analise a mensagem. `error.native` é o erro do PJSIP por trás dele (`status`, `title`, `reason`), ou `None`.

| Classe | `kind` | Quando |
|---|---|---|
| `TransportError` | `transport` | Transporte que a compilação não tem, ou diferente do que o endereço pede; handshake e certificado TLS, resolução de nome, STUN/TURN/ICE |
| `PortInUse` (um `TransportError`) | `port` | A porta SIP está ocupada |
| `CapacityError` | `capacity` | Chamadas, contas ou portas de mídia demais para o processo |
| `PoolTimeout` (também um `WaitTimeout`) | `capacity` | Nenhuma vaga de `Limits.max_calls` a tempo |
| `MediaError` | `media` | Codec, arquivo WAV, ponte de conferência, stream |
| `DeviceError` (um `MediaError`) | `device` | Placa de som: dispositivo inexistente, não abre |
| `RegistrationFailed` | `registration` | REGISTER recusado; `code` e `reason`. Sem resposta o código é 503 e `reason` é a causa dada pelo PJSIP, como um certificado TLS recusado |
| `AuthFailed` (um `RegistrationFailed`) | `auth` | REGISTER recusado com 401, 403 ou 407 |
| `CallFailed` | `call` | A chamada terminou antes do que você esperava; `code` e `reason` |
| `CallEnded` | `ended` | Uma ação numa chamada que já acabou |
| `WaitTimeout` (também um `TimeoutError`) | `timeout` | Uma espera esgotou |
| `PhoneError` | `error` | Qualquer outro; leia `native` |

Configurações erradas levantam `ValueError` antes de qualquer coisa começar.

### Cancelamento

Cancelar a tarefa que espera (`task.cancel()`, `asyncio.timeout()`, Ctrl+C) é seguro em qualquer ponto. Isso interrompe a espera, não o PJSIP: o que já foi enviado a ele ainda roda, e o que ele começou é desfeito.

| Cancelado dentro de | O que sobra |
|---|---|
| `phone.dial()`, `phone.call()` | Nenhuma chamada: a que estava sendo discada é desligada e a vaga de `Limits` fica livre. Se `dial()` já tinha retornado, a chamada é sua para desligar |
| `call.answer()` | A chamada, atendida ou ainda tocando: leia `call.state` |
| `call.play()`, `phone.play()`, `playing()` | O som para e o player é liberado |
| `call.recording()`, `phone.recording()` | O arquivo fica completo, com o que foi gravado até ali |
| `call.hangup()` | A chamada termina mesmo assim; só a espera pelo relatório para |
| `call.audio()`, `call.events()`, `phone.events()` | O stream é fechado |
| `phone.account()` | Nenhuma conta: ela é fechada de novo, com a porta SIP |

## PJSUA2 direto

```python
from simple_phone import pjsua2 as pj
```

Este build aceita 128 chamadas e 64 contas por processo; os padrões do PJSIP são 4 e 8. Duas regras valem para qualquer código Python sobre PJSUA2:

- Guarde `info = call.getInfo()` numa variável antes de percorrer `info.media`. Sem isso, os itens apontam para memória liberada.
- Nenhum `Call`, `Account` ou `Buddy` pode viver depois de `libDestroy()`.
