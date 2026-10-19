# flaviometro-bot

## Alternativa para vídeos públicos do Facebook

Quando yt-dlp e gallery-dl não conseguem baixar um link do Facebook, o bot pode usar uma instância própria da API Cobalt. Essa alternativa é opcional e só é ativada quando `COBALT_API_URL` está configurada no Railway.

Para habilitá-la, implante a imagem oficial `ghcr.io/imputnet/cobalt:11` como um segundo serviço no mesmo projeto e ambiente Railway, com o nome `cobalt`. Mantenha esse serviço sem domínio público. Configure:

- No serviço Cobalt: `API_URL=http://cobalt.railway.internal:9000/`
- No serviço do bot: `COBALT_API_URL=http://cobalt.railway.internal:9000`

Se a instância Cobalt exigir chave de API, configure também `COBALT_API_KEY` no serviço do bot. Sem a variável `COBALT_API_URL`, o fluxo atual continua funcionando e o bot informa que a alternativa do Facebook não está configurada.

O Cobalt suporta apenas vídeos do Facebook que estejam acessíveis publicamente. Conteúdo privado ou que exija login continuará indisponível.