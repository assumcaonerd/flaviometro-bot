# Transcrição de voz no Workers Free

O Worker substitui a chamada periódica a getUpdates, com espera de até 40 segundos.
Como o Telegram tem uma fila única por bot, os dados de todas as atualizações
passam pela Cloudflare, inclusive mensagens que não serão transcritas. O Worker
encaminha as demais atualizações ao bot existente. As duas pontas verificam HMAC.
O bot não envia o token nas consultas. A Cloudflare precisa de uma cópia do token
como segredo para consultar o Telegram e responder no privado.

A fila recebe apenas identificadores, tamanho e dados de autorização das gravações.
A inscrição é verificada antes do download, exceto para o dono e a lista liberada.
A Cloudflare baixa os áudios diretamente do Telegram, executa o Whisper em português e
responde pelo Telegram. Áudio de até 20 MB, mensagens de voz e documentos MP3, M4A,
WAV, OGG e Opus são reconhecidos no privado. Arquivos inválidos, indisponibilidade
da IA ou esgotamento da cota oferecem a alternativa local. Nenhuma transcrição
de áudio é executada no Railway. O tráfego de controle e os outros recursos do
bot continuam sujeitos à medição normal do Railway.

## Ativação

1. Confirme que a conta escolhida está no Workers Free. O plano pago permite
   cobranças acima da franquia. Não habilite cobrança ou mudança de plano.
2. Na pasta cloudflare com Wrangler 4 autenticado, use `npx wrangler whoami`
   e confira a conta. Crie a fila com `npx wrangler queues create flaviometro-voz`
   se ela ainda não existir para este bot.
3. Valide com `node --test test.mjs` e `npx wrangler deploy --dry-run`.
   Publique com `npx wrangler deploy`. Configure o segredo com
   `npx wrangler secret put TELEGRAM_BOT_TOKEN` no prompt protegido.
   Use o mesmo token do bot, nunca em código, histórico de comandos ou Git.
4. Confirme os vínculos AI e VOICE e o consumidor da fila. Um POST sem assinatura
   para /poll deve ser recusado. Não ative um segundo processo de polling.
5. Configure apenas `VOICE_RELAY=https://flaviometro-voz.<subdomínio>.workers.dev`
   no serviço do bot depois de validar a conta e os vínculos. Não inclua /poll.
   Verifique a saúde do bot, uma gravação curta e um comando de texto.

Para desativar, remova VOICE_RELAY e publique o serviço do bot novamente.
Se o Worker falhar, o bot volta ao polling direto por cinco minutos, sem
transcrever novos áudios no Railway. Filas têm entrega pelo menos uma vez.
Uma interrupção pode causar resposta duplicada ou exigir reenvio da mensagem.
Não há armazenamento permanente de arquivos de áudio ou de transcrições no Worker.

[Franquia da IA](https://developers.cloudflare.com/workers-ai/platform/pricing/)
· [Limites de Queues](https://developers.cloudflare.com/queues/platform/pricing/)
