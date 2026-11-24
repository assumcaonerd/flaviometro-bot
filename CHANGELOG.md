# Histórico de alterações

## 24/11/2026: estabilização

### Diagnóstico
- O bot estava parado desde 18/11/2026, 22h30. Instabilidades da API do Telegram (erros 502 e timeouts)
  faziam o watchdog antigo encerrar o processo após 60 s sem resposta bem-sucedida. O serviço no Railway
  estava, de fato, com política "reiniciar em falha, máximo 10 vezes" (não "sempre", como dizia o
  `railway.json`). Depois de 10 encerramentos, o Railway parou de reiniciar: estado CRASHED.
- Os logs antigos gravavam o token do bot completo nas mensagens de erro de rede.
- As 9 alterações pendentes no ambiente Railway não pertencem ao bot: criam um serviço separado de
  triagem de e-mail (branch `email-triage-private`). Foram deixadas intactas.
- Vídeos do Facebook chegam em AV1, formato que o app Fotos do iPhone não aceita; vídeos menores que
  49 MB não passavam por conversão.
- Nenhum resquício da integração Cobalt no código ou na infraestrutura.

### Correções no código
- Dono definido por `OWNER_ID`/`allowed.json`; nunca mais registrado automaticamente.
- Uso livre restrito ao canal oficial, seu grupo de comentários e chats liberados.
- Proteção contra SSRF (links curtos, Kwai, leitura de páginas).
- Normalização de todo vídeo para MP4 H.264/AAC com faststart.
- Fila de downloads (`MAX_JOBS`) e pool de threads do Telegram (`WORKERS`).
- Polling resiliente (401, 409, webhook), watchdog só para travamento real, healthcheck `/health`.
- Avisos ao dono (bot no ar; falhas seguidas por rede), comandos `/status` e `/teste`.
- Filtro que remove o token de qualquer linha de log.
- Gravação atômica das configurações; volume persistente.
- Mensagem de erro do Facebook distingue vídeo apagado de exigência de login.
- Logs sem nome de usuário e sem query strings das URLs.

### Infraestrutura
- Railway: política de reinício Always, healthcheck, Dockerfile e 1 réplica gravados no serviço;
  volume de 5 GB em `/data`; variáveis `OWNER_ID` e `DATA_DIR`.
- `railway.json` removido (o Railway deixa de ler esse formato em 01/12/2026).
- Dependências com versão exata; Dependabot semanal; CI com ffmpeg e build Docker.
- Dockerfile verifica as ferramentas no build.

### Testes
- 22 testes automatizados (eram 13), incluindo conversão real de vídeo e regras de segurança.
- `tools/selftest_local.py` e `/teste` para testes reais.
