import test from 'node:test';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
import worker, {audioRef,processAudio,split} from './worker.mjs';

const privateMsg={chat:{type:'private',id:7},from:{id:7},message_id:5};
const voice={...privateMsg,voice:{file_id:'voice',file_size:32}};
const key='test-only';
const mac=s=>createHmac('sha256',key).update(s).digest('hex');
const env={TELEGRAM_BOT_TOKEN:key};
const ok=result=>Response.json({ok:true,result});

test('Seleciona apenas áudio privado e mensagens de voz',()=>{
  assert.equal(audioRef(voice).file,'voice');
  assert.equal(audioRef({...voice,chat:{type:'group',id:7}}),undefined);
  for(const name of ['a.M4A','a.mp3','a.wav','a.ogg']){
    assert.equal(audioRef({...privateMsg,document:{file_id:'a',file_name:name}}).file,'a');
  }
  assert.equal(audioRef({...privateMsg,document:{file_id:'a',file_name:'a.mp4'}}),undefined);
});

test('Recusa assinatura inválida ou antiga antes de consultar o Telegram',async t=>{
  const fetch=t.mock.method(globalThis,'fetch',()=>{throw Error()});
  for(const body of ['{}','{"time":1}']){
    const response=await worker.fetch(new Request('https://example.com/poll',{method:'POST',body,
      headers:{'Content-Length':String(body.length),'X-Signature':body==='{}'?'x':mac('flaviometro-poll-v1:'+body)}}),env);
    assert.ok([400,403].includes(response.status));
  }
  assert.equal(fetch.mock.callCount(),0);
});

test('Fila só com referência e resposta assinada com avanço do offset',async t=>{
  const normal={update_id:10,message:{...privateMsg,text:'oi'}};
  const calls=t.mock.method(globalThis,'fetch',async()=>ok([normal,{update_id:11,message:voice}]));
  const body=JSON.stringify({time:Math.floor(Date.now()/1000),owner:7,allowed:[7],channel:-5,offset:10});
  const sign=mac('flaviometro-poll-v1:'+body);
  let jobs;
  const res=await worker.fetch(new Request('https://example.com/poll',{method:'POST',body,
    headers:{'Content-Length':String(body.length),'X-Signature':sign}}),
    {...env,VOICE:{sendBatch:async batch=>{jobs=batch}}});
  const raw=await res.text();
  assert.equal(res.headers.get('X-Signature'),mac('flaviometro-result-v1:'+sign+':'+raw));
  assert.deepEqual(JSON.parse(raw),{updates:[normal],next:12});
  assert.equal(calls.mock.callCount(),1);
  assert.deepEqual(jobs,[{body:{id:7,reply:5,file:'voice',size:32,channel:-5,privileged:true}}]);
});

test('Sem inscrição ou acima de 20 MB não baixa o arquivo',async t=>{
  const calls=t.mock.method(globalThis,'fetch',async()=>ok({status:'left'}));
  await processAudio({...audioRef(voice),channel:-5},env);
  await processAudio({...audioRef(voice),privileged:true,size:21000000},env);
  assert.deepEqual(calls.mock.calls.map(x=>x.arguments[0].split('/').pop()),['getChatMember','sendMessage','sendMessage']);
});

test('O áudio vai do Telegram à IA e na falta de cota é oferecido o modo local',async t=>{
  const sent=[];
  t.mock.method(globalThis,'fetch',async(url,req)=>{
    if(url.endsWith('getFile'))return ok({file_path:'voice/clip.oga',file_size:5});
    if(url.includes('/file/'))return new Response('audio');
    sent.push(JSON.parse(req.body).text);return ok({});
  });
  for(const fail of [false,true]){
    const AI={run:async(model,params)=>{
      assert.equal(params.language,'pt');
      assert.equal(await new Response(params.audio.body).text(),'audio');
      if(fail)throw Error('quota');
      return {text:'Bom dia!'};
    }};
    await processAudio({...audioRef(voice),privileged:true},{...env,AI});
  }
  assert.match(sent[0],/Bom dia!/);
  assert.match(sent[1],/github.io/);
  const long='a'.repeat(3899)+'🎵'.repeat(2050);
  assert.equal(split(long).join(''),long);
  assert.ok(split(long).every(s=>s.length<=3900 && s.isWellFormed()));
});

test('Bloqueia redirecionamento sem usar redirect error incompatível com workerd', async t=>{
  const calls=t.mock.method(globalThis,'fetch',async()=>new Response(null,{status:302,
    headers:{Location:'https://example.invalid'}}));
  await assert.rejects(processAudio({...audioRef(voice),privileged:false,channel:-5},env),/redirect/);
  assert.equal(calls.mock.callCount(),1);
  assert.equal(calls.mock.calls[0].arguments[1].redirect,'manual');
});
