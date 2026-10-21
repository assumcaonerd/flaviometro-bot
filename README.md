# Flaviômetro Bot

Bot de Telegram para baixar mídia de publicações. Produção no serviço
`flaviometro-bot` do Railway, com origem na branch `main` deste repositório.

## Texto e legendas

O bot envia primeiro o vídeo ou a imagem. Em seguida, envia o texto da publicação
em mensagens separadas, pronto para copiar, quando a plataforma o disponibiliza.
Textos longos são divididos sem perder conteúdo. Os metadados são reaproveitados
do download por yt-dlp, gallery-dl ou Instaloader. Se necessário, há uma consulta
adicional aos extratores e aos metadados da página.

Para vídeos, o bot também procura arquivos de legendas em português e inglês,
quando disponíveis. Falhas nessa busca não impedem a entrega da mídia.
Conteúdo privado, restrito ou sujeito a login pode continuar indisponível.

## Execução

- `TELEGRAM_BOT_TOKEN`: segredo obrigatório, configurado somente no Railway.
- `DATA_DIR`: diretório opcional, padrão `/tmp/flaviobot`.
- Manter uma única réplica, pois o bot usa long polling.
- O Dockerfile instala Python, Bun e ffmpeg, além das dependências de requirements.txt.
- Cookies e ajustes locais em `/tmp` são temporários e não sobrevivem a uma substituição do contêiner.

## Validação

`python -m unittest discover -s tests -v`

Os testes verificam extração de texto, caracteres e emojis, repetição de envio,
reaproveitamento de metadados e entrega da mídia antes das consultas adicionais.
Usam respostas simuladas e não enviam mensagens reais nem acessam redes sociais.

Após cada publicação, confirmar o commit em produção, o estado `SUCCESS`, uma
réplica online e o log `Telegram conectado; polling ativo`. O log de inicialização
inclui o commit informado pelo Railway.
