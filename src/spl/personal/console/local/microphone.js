export const recorderType=(recorder=globalThis.MediaRecorder)=>['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4'].find(t=>recorder?.isTypeSupported?.(t))||null;
export class Microphone {
 constructor(changed,complete,filename='dictation'){this.filename=filename;this.changed=changed;this.complete=complete;this.state='idle';this.epoch=0;}
 notify(state,error=''){this.state=state;this.error=error;this.changed();}
 async start(){
  if(['permission','recording','stopping'].includes(this.state))return;
  const epoch=++this.epoch,type=recorderType();this.discard=false;
  if(!type||!globalThis.navigator?.mediaDevices?.getUserMedia){this.notify('error','Microphone recording is unsupported here. Choose an audio file in Transcribe.');return;}
  this.notify('permission','Waiting for microphone permission. Allow access in the browser, or cancel.');
  try{
   const stream=await navigator.mediaDevices.getUserMedia({audio:true});
   if(epoch!==this.epoch||globalThis.document?.visibilityState==='hidden'){stream.getTracks().forEach(t=>t.stop());if(epoch===this.epoch)this.notify('idle');return;}
   this.stream=stream;this.parts=[];this.bytes=0;this.started=Date.now();
   this.hidden=()=>{if(epoch===this.epoch&&document.visibilityState==='hidden'){this.cancel();this.notify('error','Recording stopped because this page was hidden. Start a new recording when ready.');}};
   globalThis.document?.addEventListener?.('visibilitychange',this.hidden);
   const Recorder=globalThis.MediaRecorder;this.recorder=new Recorder(stream,{mimeType:type});
   this.recorder.ondataavailable=ev=>{if(epoch!==this.epoch)return;if(ev.data.size){this.bytes+=ev.data.size;if(this.bytes>8*1024**2){this.cancel();this.notify('error','The recording reached 8 MiB. Use a shorter recording or choose an audio file.');return;}this.parts.push(ev.data);}};
   this.recorder.onstop=()=>{if(epoch!==this.epoch||this.discard)return;const parts=this.parts;this.release();if(!parts.some(p=>p.size)){this.notify('error','No audio was recorded. Check the microphone and try again. Your draft is kept.');return;}this.notify('idle');this.complete(new File(parts,this.filename+'.'+(type.includes('webm')?'webm':type.includes('ogg')?'ogg':'mp4'),{type}));};
   this.recorder.onerror=()=>{if(epoch!==this.epoch)return;this.cancel();this.notify('error','The browser stopped recording. Check microphone access, then try again.');};
   const Audio=globalThis.AudioContext||globalThis.webkitAudioContext;
   if(Audio){this.context=new Audio();this.analyser=this.context.createAnalyser();this.analyser.fftSize=256;this.context.createMediaStreamSource(stream).connect(this.analyser);this.samples=new Uint8Array(256);}
   this.recorder.start(1000);this.notify('recording');this.tick();
  }catch(error){
   if(epoch!==this.epoch)return;this.release();
   const errors={AbortError:'The microphone request was interrupted. Try again or choose an audio file.',OverconstrainedError:'The microphone could not provide a supported recording format. Choose another device or an audio file.',NotAllowedError:'Microphone access was denied. Allow it in the browser settings, or choose an audio file.',NotFoundError:'No microphone was found. Connect a microphone or choose an audio file.',NotReadableError:'The microphone is busy or unavailable. Close the other app using it and try again.',SecurityError:'Microphone access is blocked by this browser. Use a supported browser or choose an audio file.',NotSupportedError:'This browser cannot record a supported audio format. Choose an audio file.'};
   if(!errors[error.name]){this.notify('error','The recorder could not start. Check microphone access, then try again.');throw error;}
   this.notify('error',errors[error.name]);
  }
 }
 tick(){
  if(this.state!=='recording')return;
  if(globalThis.document?.visibilityState==='hidden'){this.cancel();this.notify('error','Recording stopped because this page was hidden. Start a new recording when ready.');return;}
  const elapsed=(Date.now()-this.started)/1000;if(elapsed>=180){this.stop();return;}
  const time=document.getElementById('dictation-time'),meter=document.getElementById('dictation-level');
  if(time)time.textContent=Math.floor(elapsed/60)+':'+String(Math.floor(elapsed)%60).padStart(2,'0');
  if(meter&&this.analyser){this.analyser.getByteTimeDomainData(this.samples);meter.value=Math.min(1,Math.sqrt(this.samples.reduce((sum,n)=>sum+((n-128)/128)**2,0)/this.samples.length)*4);}
  this.frame=requestAnimationFrame(()=>this.tick());
 }
 release(){this.stream?.getTracks().forEach(t=>t.stop());this.stream=null;globalThis.document?.removeEventListener?.('visibilitychange',this.hidden);this.hidden=null;if(this.frame)cancelAnimationFrame(this.frame);this.frame=null;if(this.context&&this.context.state!=='closed')void this.context.close();this.context=null;this.analyser=null;}
 stop(){if(this.recorder?.state==='recording'){this.notify('stopping');this.recorder.stop();}}
 cancel(notify=true){this.discard=true;this.epoch++;if(this.recorder?.state==='recording')this.recorder.stop();this.release();this.state='idle';if(notify)this.changed();}
}
