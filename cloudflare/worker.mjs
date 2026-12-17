// Somente Workers Free. A consulta autenticada substitui getUpdates no bot.
// A fila contém referências do Telegram, nunca o binário ou a transcrição.
const limit = 20 * 1024 * 1024;
const local = 'https://assumcaonerd.github.io/flaviometro-bot/';
const encoder = new TextEncoder();

async function telegram(env, method, data) {
  const response = await fetch('https://api.telegram.org/bot'+env.TELEGRAM_BOT_TOKEN+'/'+method, {
    method:'POST', redirect:'manual', headers:{'Content-Type':'application/json'},
    body:JSON.stringify(data)
  });
  if (response.status >= 300 && response.status < 400) throw new Error('redirect');
  const body = await response.json();
  if (!body.ok) throw new Error('telegram', {cause:body.error_code});
  return body.result;
}

export function audioRef(msg) {
  if (msg?.chat?.type !== 'private' || msg.from?.id !== msg.chat.id || msg.from.is_bot) return;
  const doc = msg.document;
  const audio = msg.voice || msg.audio || (doc &&
    (/^audio\//i.test(doc.mime_type) || /\.(mp3|m4a|wav|ogg|oga|opus)$/i.test(doc.file_name)) && doc);
  if (!audio?.file_id) return;
  return {id:msg.chat.id, reply:msg.message_id, file:audio.file_id, size:audio.file_size};
}

async function verify(request, env, body) {
  const signature=request.headers.get('X-Signature');
  if (!/^[0-9a-f]{64}$/.test(signature || '') || !env.TELEGRAM_BOT_TOKEN) return false;
  const key=await crypto.subtle.importKey('raw',encoder.encode(env.TELEGRAM_BOT_TOKEN),
    {name:'HMAC',hash:'SHA-256'},false,['verify']);
  return crypto.subtle.verify('HMAC',key,Uint8Array.from(signature.match(/../g),s=>parseInt(s,16)),
    encoder.encode('flaviometro-poll-v1:'+body));
}

async function poll(request,env){
  if(request.method!=='POST'||new URL(request.url).pathname!=='/poll'||
     Number(request.headers.get('Content-Length') || Infinity)>4096) return new Response(null,{status:404});
  const body=await request.text();
  if(!await verify(request,env,body))return new Response(null,{status:403});
  const {time,offset,channel,allowed,owner}=JSON.parse(body);
  if(!Number.isSafeInteger(time)||Math.abs(Date.now()/1000-time)>60||
     !(offset===null||Number.isSafeInteger(offset)&&offset>0))return new Response(null,{status:400});
  const updates=await telegram(env,'getUpdates',{
    offset:offset??undefined, timeout:40, limit:50,
    allowed_updates:['message','channel_post','callback_query','my_chat_member']
  });
  const forward=[], jobs=[];
  for(const update of updates){
    const audio=audioRef(update.message);
    if(!audio){forward.push(update);continue}
    jobs.push({body:{...audio,channel,privileged:!!owner&&allowed.includes(audio.id)}});
  }
  if(jobs.length)await env.VOICE.sendBatch(jobs);
  const result=JSON.stringify({updates:forward,next:updates.length?updates.at(-1).update_id+1:offset});
  const key=await crypto.subtle.importKey('raw',encoder.encode(env.TELEGRAM_BOT_TOKEN),
    {name:'HMAC',hash:'SHA-256'},false,['sign']);
  const signed=await crypto.subtle.sign('HMAC',key,encoder.encode(
    'flaviometro-result-v1:'+request.headers.get('X-Signature')+':'+result));
  const mac=Array.from(new Uint8Array(signed),b=>b.toString(16).padStart(2,'0')).join('');
  return new Response(result,{headers:{'Cache-Control':'no-store','Content-Type':'application/json','X-Signature':mac}});
}

export function split(text){
  const messages=[];
  while(text.length>3900){
    let end=text.lastIndexOf(' ',3900);
    if(end<1900)end=/[\uD800-\uDBFF]/.test(text[3899])?3899:3900;
    messages.push(text.slice(0,end));
    text=text.slice(end);
  }
  if(text)messages.push(text);
  return messages;
}

export async function processAudio(job,env) {
  const send=text=>telegram(env,'sendMessage',{chat_id:job.id,text,
    reply_parameters:{message_id:job.reply,allow_sending_without_reply:true},
    link_preview_options:{is_disabled:true}});
  const oversized='O limite do Telegram é 20 MB. Transcreva no celular em '+local;
  if(!job.privileged){
    if(!job.channel)return send('Não consegui verificar sua inscrição. Tente novamente mais tarde.');
    const member=await telegram(env,'getChatMember',{user_id:job.id,chat_id:job.channel});
    if(!['creator','administrator','member'].includes(member.status) &&
       !(member.status==='restricted'&&member.is_member))
      return send('Use /start para conferir o acesso e depois reenvie o áudio.');
  }
  if(job.size>limit)return send(oversized);
  let text;
  try{
    const file=await telegram(env,'getFile',{file_id:job.file});
    if(file.file_size>limit)return send(oversized);
    if(!file.file_path)throw new Error('file');
    const audio=await fetch('https://api.telegram.org/file/bot'+env.TELEGRAM_BOT_TOKEN+'/'+file.file_path,
      {redirect:'manual'});
    if(!audio.ok||!audio.body)throw new Error('download');
    if(Number(audio.headers.get('content-length'))>limit)return send(oversized);
    const result=await env.AI.run('@cf/openai/whisper-large-v3-turbo',{
      audio:{body:audio.body,contentType:audio.headers.get('content-type')||'application/octet-stream'},
      language:'pt',task:'transcribe',vad_filter:true
    });
    if(typeof result.text!=='string')throw new Error('inference');
    text=result.text.trim();
  }catch{
    return send('A transcrição automática está indisponível ou atingiu a cota gratuita. Use a transcrição no celular em '+local);
  }
  if(!text)return send('Não identifiquei fala no áudio.');
  for(const part of split('📝 Transcrição do áudio\n'+text))await send(part);
}

export default {
  async fetch(request,env){
    try{return await poll(request,env)}
    catch(e){return new Response(null,{status:e.cause===409?409:502})}
  },
  async queue(batch,env){
    for(const message of batch.messages){
      try{await processAudio(message.body,env)}
      catch{console.error('Falha ao responder no Telegram')}
      message.ack();
    }
  }
};
