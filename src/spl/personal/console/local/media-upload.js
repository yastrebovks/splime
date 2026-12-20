import {operationKey} from './client.js';

const K=new Uint32Array([0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2]);
const rotate=(x,n)=>(x>>>n)|(x<<(32-n));
export class SHA256 {
 constructor(){this.h=new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);this.block=new Uint8Array(64);this.length=0;this.used=0;this.w=new Uint32Array(64);}
 compress(bytes,offset=0){
  const w=this.w;
  for(let i=0;i<16;i++){const p=offset+i*4;w[i]=(bytes[p]<<24)|(bytes[p+1]<<16)|(bytes[p+2]<<8)|bytes[p+3];}
  for(let i=16;i<64;i++){const a=w[i-15],b=w[i-2];w[i]=w[i-16]+(rotate(a,7)^rotate(a,18)^(a>>>3))+w[i-7]+(rotate(b,17)^rotate(b,19)^(b>>>10));}
  let [a,b,c,d,e,f,g,h]=this.h;
  for(let i=0;i<64;i++){const t=(h+(rotate(e,6)^rotate(e,11)^rotate(e,25))+((e&f)^(~e&g))+K[i]+w[i])|0;const u=((rotate(a,2)^rotate(a,13)^rotate(a,22))+((a&b)^(a&c)^(b&c)))|0;h=g;g=f;f=e;e=(d+t)|0;d=c;c=b;b=a;a=(t+u)|0;}
  [a,b,c,d,e,f,g,h].forEach((v,i)=>{this.h[i]+=v;});
 }
 update(bytes){
  this.length+=bytes.length;let i=0;
  if(this.used){while(i<bytes.length&&this.used<64)this.block[this.used++]=bytes[i++];if(this.used===64){this.compress(this.block);this.used=0;}}
  while(i+64<=bytes.length){this.compress(bytes,i);i+=64;}
  while(i<bytes.length)this.block[this.used++]=bytes[i++];return this;
 }
 hex(){
  const bits=BigInt(this.length)*8n;this.block[this.used++]=128;
  if(this.used>56){this.block.fill(0,this.used);this.compress(this.block);this.used=0;}
  this.block.fill(0,this.used,56);for(let i=0;i<8;i++)this.block[63-i]=Number((bits>>BigInt(i*8))&255n);
  this.compress(this.block);return Array.from(this.h,n=>n.toString(16).padStart(8,'0')).join('');
 }
}
const hex=bytes=>Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
export async function uploadMedia(client,file,{progress=()=>{},signal,operation=operationKey(),purpose}={}){
 if(!file||!Number.isFinite(file.size)||file.size<0||(!file.size&&purpose!=='chat_attachment')||file.size>2*1024**3)throw new Error('Choose a file up to 2 GiB.');
 const job=await client.call('/media/uploads',{method:'POST',body:{operation_id:operation,filename:file.name||'media',bytes:file.size,...(purpose?{purpose}:{})},signal});
 const whole=new SHA256();let offset=0;
 while(offset<file.size){
  if(signal?.aborted)throw new DOMException('Upload paused.','AbortError');
  const bytes=new Uint8Array(await file.slice(offset,offset+8*1024**2).arrayBuffer());whole.update(bytes);
  if(offset+bytes.length>job.offset){
   const send=bytes.subarray(Math.max(0,job.offset-offset));const start=Math.max(offset,job.offset);
   const sha=hex(await crypto.subtle.digest('SHA-256',send));
   await client.call('/media/uploads/'+job.id+'/chunks?offset='+start,{method:'PUT',raw:send,sha256:sha,signal,timeoutMs:60000});
  }
  offset+=bytes.length;progress(offset,file.size);
 }
 return client.call('/media/uploads/'+job.id+'/finish',{method:'POST',body:{sha256:whole.hex()},signal,timeoutMs:120000});
}
