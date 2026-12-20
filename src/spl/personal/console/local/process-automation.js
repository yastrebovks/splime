/** Owner-intended shortcuts over existing Home CAS; no execution on save. */
import {escapeText as e,operationKey} from './client.js';
import {saveModelDraft,readModelDraft,clearModelDraft} from './model-selector.js';
export class ProcessAutomation {
 constructor(client,h){this.client=client;this.h=h;this.notice='';this.error='';this.busy=false;}
 schedule(context){const q=new URLSearchParams({process:context.processId,version:context.version});this.h.open('schedules?'+q);}
 async pin(context){if(this.busy)return;const owner=this.h.owner(),installation=this.client.session?.installation_id,valid=()=>this.h.owns(owner)&&this.client.session?.installation_id===installation,scope='home-pin:'+context.processId+':'+context.version;this.busy=true;this.error='';this.h.render();
  try{let pending=readModelDraft(this.client,'studio',scope);let home=await this.client.call('/experience/home');
   if(!valid())return;const present=()=>home.actions?.some(x=>x.kind==='process'&&x.id===context.processId&&x.version===context.version);
   if(!present()){pending=pending||{operation_id:operationKey(),action:'pin_process',expected_revision:home.revision,process_id:context.processId,version:context.version};saveModelDraft(this.client,'studio',scope,pending);await this.client.call('/experience/home',{method:'POST',body:pending});home=await this.client.call('/experience/home');}
   if(!valid())return;if(present()){clearModelDraft(this.client,'studio',scope);this.notice='This exact saved version is pinned to Home. No work was started.';}else this.error='Pin acceptance is unconfirmed. Check Home before repeating.';
  }catch(err){if(this.h.owns(owner)&&!this.client.isSessionLoss(err))this.error=err.publicMessage||'Pin acceptance is unconfirmed. Click Pin again to read Home before repeating the same saved operation.';}
  finally{this.busy=false;if(this.h.owns(owner))this.h.render();}
 }
 panel(){return this.error?`<p role="alert">${e(this.error)}</p>`:this.notice?`<p role="status">${e(this.notice)}</p>`:'';}
}
