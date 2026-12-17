// @fugood/node-whisper-wasm 1.2.0-rc.3, build single-thread.
// Modelo multilíngue ggml-base-q5_1.bin de ggerganov/whisper.cpp.
import { configureWasm, initWhisper } from './index.js';
configureWasm({ worker: false, threads: false });
let engine;
self.onmessage = async ({data}) => {
  try {
    if (!engine) {
      engine = await initWhisper({
        filePath: new URL('./base-q5.bin', import.meta.url).href,
        useGpu: false, worker: false, cacheModel: true,
      });
      postMessage({ready:true});
      return;
    }
    const {result} = await engine.transcribeData(data, {
      language:'pt', maxThreads:1, suppressNst:true, temperature:0,
    }).promise;
    postMessage({text:result.trim()});
  } catch (e) {
    postMessage({error:true, loading:!engine});
  }
};
