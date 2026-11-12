# Assistente privado de e-mail

Worker independente para monitorar a caixa Gmail do titular, resumir mensagens novas com a OpenAI API e enviar a recomendação ao bot privado do Telegram. Ele só lê e recomenda; não responde, arquiva nem apaga mensagens.

## Variáveis obrigatórias

- `GMAIL_USER`: endereço Gmail monitorado.
- `GMAIL_APP_PASSWORD`: senha de app do Google, guardada como variável secreta.
- `TELEGRAM_BOT_TOKEN`: token atual do bot privado, guardado como variável secreta.
- `OPENAI_API_KEY`: chave da OpenAI API, guardada como variável secreta.
- `OPENAI_MODEL`: modelo habilitado para Responses API. Padrão: `gpt-4.1-mini`.

Variáveis opcionais:

- `TELEGRAM_CHAT_ID`: substitui o destino privado padrão do proprietário.

- `POLL_SECONDS`: intervalo de leitura, padrão 30 segundos.
- `IMAP_HOST`: padrão `imap.gmail.com`.
- `DATA_DIR`: padrão `/data`; monte um volume persistente nesse caminho.
- `LOG_LEVEL`: padrão `INFO`.

Na primeira inicialização, o worker grava o UID mais recente como ponto inicial e não envia mensagens antigas. Depois, cada e-mail novo é processado e o UID é salvo somente depois da notificação chegar ao Telegram.

O conteúdo do e-mail é enviado para a OpenAI API para produzir a triagem. A instrução do modelo trata o e-mail como conteúdo não confiável. O corpo e os anexos não são gravados nos logs nem no arquivo de estado.

## Railway

Criar um serviço próprio a partir deste repositório, definir o diretório raiz como `/email-assistant`, conectar à branch `email-triage-private`, montar um volume em `/data` e cadastrar as variáveis acima. Não reutilizar nem substituir o token do serviço comunitário Flaviômetro.
