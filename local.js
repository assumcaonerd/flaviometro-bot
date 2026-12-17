// Decodifica em trechos para não expandir gravações longas inteiras na memória.
async function* samples(file) {
  const M=Mediabunny;
  const input=new M.Input({source:new M.BlobSource(file),formats:M.ALL_FORMATS});
  try {
    const track=await input.getPrimaryAudioTrack();
    if(!track || !await track.canDecode()){
      const decoder=new OfflineAudioContext(1,1,16000);
      const decoded=await decoder.decodeAudioData(await file.arrayBuffer());
      for(let i=0;i<decoded.length;i+=480000){
        const mono=new Float32Array(Math.min(480000,decoded.length-i));
        for(let c=0;c<decoded.numberOfChannels;c++){
          const ch=decoded.getChannelData(c);
          for(let j=0;j<mono.length;j++)mono[j]+=ch[i+j]/decoded.numberOfChannels;
        }
        yield mono;
      }
      return;
    }
    let group=[], seconds=0;
    for await(const {buffer} of new M.AudioBufferSink(track).buffers()){
      group.push(buffer);seconds+=buffer.duration;
      if(seconds>=29.8){
        yield await downmix(group,seconds);
        group=[];seconds=0;
      }
    }
    if(group.length)yield await downmix(group,seconds);
  }finally{input.dispose()}
}
async function downmix(group,seconds){
  const ctx=new OfflineAudioContext(1,Math.ceil(seconds*16000),16000);
  let offset=0;
  for(const buffer of group){
    const source=ctx.createBufferSource();
    source.buffer=buffer;source.connect(ctx.destination);source.start(offset);
    offset+=buffer.duration;
  }
  return (await ctx.startRendering()).getChannelData(0);
}
function request(worker,data,signal){
  return new Promise((resolve,reject)=>{
    const abort=()=>reject(new Error('cancel'));
    signal.addEventListener('abort',abort,{once:true});
    worker.onmessage=({data})=>{
      signal.removeEventListener('abort',abort);
      if(data.error)reject(new Error(data.loading?'model':'audio'));
      else resolve(data);
    };
    worker.onerror=()=>reject(new Error('model'));
    worker.postMessage(data);
  });
}
const speechFile=byId('speechFile'),run=byId('run'),choose=byId('choose'),stop=byId('stop'),
      note=byId('note'),words=byId('words'),copy=byId('copy'),panel=byId('panel');
let active;
function resetTranscript(){
  panel.hidden=true;words.value='';note.textContent='';copy.textContent='Copiar texto';
}
async function recognize(source){
  if(!source||active||current)return;
  const controller=active=new AbortController();
  const {signal}=controller;
  resetTranscript();words.hidden=copy.hidden=true;panel.hidden=false;pick.hidden=run.hidden=choose.hidden=true;stop.hidden=false;
  note.textContent='Preparando a transcrição no aparelho… Mantenha a tela aberta.';
  let worker;
  try{
    worker=new Worker('./speech/recognize.js',{type:'module'});
    await request(worker,null,signal);
    note.textContent="Transcrevendo em português… Mantenha a tela aberta.";
    let seconds=0;
    for await(const data of samples(source)){
      if(signal.aborted)break;

      seconds+=data.length/16000;
      if(!data.some(v=>Math.abs(v)>.003))continue;
      const {text}=await request(worker,data,signal);
      if(text)words.value+=(words.value?' ':'')+text;
      note.textContent=Math.round(seconds)+' segundos processados';
    }
    note.textContent=words.value?'Transcrição pronta. Revise antes de usar.':'Não identifiquei fala no áudio.';
  }catch(e){
    note.textContent=e.message==='model'?'Não foi possível carregar o modelo. Confira a conexão ou use um navegador atualizado.':
      'Não consegui terminar. Tente um trecho menor em MP3 ou WAV.';
  }finally{
    worker?.terminate();active=null;
    if(signal.aborted)note.textContent='Transcrição cancelada.';
    words.hidden=copy.hidden=!words.value;stop.hidden=true;
    pick.hidden=run.hidden=choose.hidden=false;
  }
}
run.onclick=()=>recognize(outputFile);
choose.onclick=()=>speechFile.click();
speechFile.onchange=()=>{const f=speechFile.files[0];speechFile.value='';recognize(f)};
stop.onclick=()=>active?.abort();
copy.onclick=async()=>{
  try{await navigator.clipboard.writeText(words.value);copy.textContent='Texto copiado'}
  catch{words.select();note.textContent='Texto selecionado. Use a opção Copiar do aparelho.'}
};
