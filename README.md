# Flaviômetro Bot

Bot de Telegram (t.me/Flaviometro_bot) que baixa vídeos, fotos e o texto de publicações de
Instagram, X, YouTube, TikTok, Kwai, Pinterest e Facebook e entrega tudo no Telegram.

Produção: serviço `flaviometro-bot` no Railway (projeto `flaviometro-bot`, ambiente `production`),
com deploy automático a partir da branch `main` deste repositório.

## Áudio e texto no celular

Na conversa privada, digite `/audio` ou `/start` e toque em **Áudio e texto no celular**.
Escolha o vídeo da galeria, mantenha a tela aberta e salve ou compartilhe o áudio.
Para vídeos acima de 20 MB enviados no chat, o bot oferece o mesmo botão.
Para manter o vídeo fora do Telegram, abra a ferramenta antes de selecionar o vídeo.

A [ferramenta pública](https://assumcaonerd.github.io/flaviometro-bot/) fica na branch
`gh-pages`, separada do serviço no Railway. O navegador lê o arquivo localmente com
Mediabunny e gera MP3 com LAME. Quando falta suporte para decodificar AAC, mantém
a faixa em M4A. A capacidade depende da memória e dos codecs do aparelho.
Se o Telegram impedir salvar ou compartilhar, abra a página no Safari ou Chrome.
Toque em **Transcrever este áudio** após a extração ou em **Transcrever um arquivo de áudio**
para escolher uma gravação. O Whisper Base quantizado funciona em português no navegador.
O primeiro uso baixa cerca de 65 MB. O navegador pode guardar o modelo para uso posterior.
O vídeo e o áudio permanecem no aparelho. A transcrição automática pode errar palavras.

## Mensagens de voz e áudio no Telegram

A integração opcional em [cloudflare](cloudflare/README.md) usa Workers Free,
Queues e Workers AI. Sem `VOICE_RELAY`, o bot continua consultando o Telegram diretamente
e a transcrição das mensagens de voz pelo Worker fica desligada.
O processamento preexistente dos vídeos enviados ao bot permanece no Railway.

## Vídeos enviados ao bot

Na conversa privada, envie um vídeo, uma mensagem de vídeo ou um arquivo de vídeo
de até 20 MB (limite de download da API do Telegram). O bot responde com o MP3
e a transcrição da fala em mensagens de texto. O idioma padrão é português. Use `WHISPER_LANGUAGE=auto` para detecção automática.
Não há leitura de texto na imagem. Em grupos e canais continua valendo o fluxo por link.

O Docker inclui whisper.cpp, Whisper Base multilíngue quantizado e Silero VAD.
O processamento é local, sem chave de API adicional. Fora do Docker, disponibilize
`whisper-cli` no PATH e os arquivos `model.bin` e `vad.bin` do Dockerfile em
`WHISPER_DIR` (padrão `/opt/whisper`). Uma transcrição roda por vez, com até
15 minutos de processamento. Se ela falhar, o MP3 já enviado continua disponível.
Os arquivos temporários são removidos ao fim do processamento.

## Como funciona

1. O usuário manda um link (conversa privada, canal oficial ou grupo de comentários do canal).
2. Na conversa privada, o bot confere se a pessoa está inscrita no canal oficial do Capitão Assumção (@depcapitaoassumcao).
3. O link é baixado por yt-dlp, gallery-dl ou Instaloader, com alternativas automáticas.
4. Todo vídeo é convertido, se necessário, para MP4 H.264 + AAC com `faststart`,
   formato aceito pelo app Fotos do iPhone. Vídeos acima de 49 MB são comprimidos.
5. O bot envia a mídia, depois o texto da publicação (pronto para copiar) e as legendas, quando existem.

Downloads simultâneos são limitados por `MAX_JOBS`. Quem chega quando todos estão ocupados
recebe o aviso "na fila" e é atendido em seguida.

## Configuração (variáveis no Railway)

| Variável | Obrigatória | Função |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | sim | Token do @BotFather |
| `OWNER_ID` | sim | ID numérico do dono (comandos administrativos) |
| `DATA_DIR` | sim | `/data/flaviobot` (volume persistente montado em `/data`) |
| `CHANNEL_ID`, `CHANNEL_INVITE` | não | Sobrescrevem o canal de `channel.json` |
| `OPEN_CHATS` | não | IDs extras de grupos com uso livre, separados por vírgula |
| `MAX_JOBS` | não | Downloads simultâneos (padrão 3) |
| `WORKERS` | não | Threads de atendimento do Telegram (padrão 8) |
| `ALERT_AFTER` | não | Falhas seguidas de uma rede antes de avisar o dono (padrão 3) |
| `SELFTEST_URLS` | não | JSON que sobrescreve `selftest_urls.json` |
| `SELFTEST_ON_START` | não | `1` = teste real automático após cada deploy, entregue ao dono e registrado no log |
| `SELFTEST_EVERY_HOURS` | não | Repete o teste automático a cada N horas (padrão 0, desligado) |

Configurações do serviço no Railway (definidas no painel/API, não em arquivo):
política de reinício **Always**, 1 réplica, healthcheck `/health` com 180 s, Dockerfile na raiz,
volume `flaviometro-bot-volume` montado em `/data`.

**Nunca rode duas cópias com o mesmo token** (long polling). Para testes locais, crie outro bot no @BotFather.

## Comandos

| Comando | Quem | Função |
|---|---|---|
| `/start`, `/help` | todos | Instruções |
| `/meuid` | todos | Mostra o ID do Telegram |
| `/entrei` | todos | Confere a inscrição no canal |
| `/canal [@canal ou ID] [convite]` | dono | Mostra ou troca o canal obrigatório |
| `/status` | dono | Versão, tempo no ar, fila, versões dos extratores, falhas por rede |
| `/teste [links...]` | dono | Teste real: baixa e entrega no Telegram um link de cada plataforma |

## Monitoramento e recuperação

- `/health` responde 200 só quando o bot está conectado ao Telegram. O Railway só aprova um deploy assim.
- O watchdog reinicia o processo apenas se a chamada ao Telegram travar por mais de 120 s.
  Instabilidades do Telegram (502, timeouts) não derrubam mais o bot.
- Token inválido (401), webhook ativo e conflito com outra instância (409) são tratados e explicados no log.
- O dono recebe mensagem quando o bot volta ao ar e quando uma rede falha `ALERT_AFTER` vezes seguidas.
- O token nunca aparece nos logs (filtro de redação).

## Manutenção

- **Redes sociais mudam com frequência.** Quando uma plataforma parar, quase sempre a solução é atualizar
  yt-dlp ou gallery-dl. O Dependabot abre um PR toda segunda-feira com as novas versões; o CI roda os testes
  e o build Docker. Aprovar e fazer merge publica no Railway.
- Depois de cada deploy: mandar `/teste` ao bot e conferir que as 7 plataformas retornam ✅.
- Cookies (Instagram stories, conteúdo restrito): colocar `instagram.txt`, `facebook.txt` etc. em
  `/data/flaviobot/cookies/` no volume.

## Testes

```
python -m unittest discover -s tests -v      # 22 testes, sem rede (exceto conversão ffmpeg local)
python tools/selftest_local.py               # downloads reais, sem Telegram
```

No Telegram, o teste de aceitação é o comando `/teste`.

## Histórico

Ver `CHANGELOG.md`.
