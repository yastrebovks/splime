/** Scoped inference configurations; this surface never grants Function execution. */
import {escapeText as e,operationKey} from './client.js';
export class ModelAPIScreen {
 constructor(client,hooks){this.client=client;this.h=hooks;this.reset();}
 reset(){this.draft={name:'',expires:'3600',profiles:[],operations:['chat'],mcp:''};this.models=[];this.connections=[];this.mcp=[];this.newConfig=null;this.error='';this.busy=false;this.pending=null;}
 retire(){this.newConfig=null;this.pending=null;this.busy=false;}
 input(target){
  if(target.closest?.('form')?.id!=='model-api-create')return false;
  const name=target.name;
  if(name==='profile'||name==='operation'){
   const key=name==='profile'?'profiles':'operations',values=new Set(this.draft[key]);
   if(target.checked)values.add(target.value);else values.delete(target.value);this.draft[key]=[...values];
  }else if(['name','expires','mcp'].includes(name))this.draft[name]=target.value;
  else return false;
  return true;
 }
 async enter(){const owner=this.h.owner();try{
  const [catalog,connections,mcp]=await Promise.all(['/local-ai/catalog','/model-api/connections','/registry/mcp/connections'].map(p=>this.client.call(p)));
  if(!this.h.owns(owner))return;this.models=catalog.profiles.filter(p=>p.state==='ready');this.connections=connections;this.mcp=mcp.filter(c=>!c.revoked&&c.expires_at*1000>Date.now());
 }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error))this.error=error.publicMessage||'Model API connections could not be read.';}
 finally{if(this.h.owns(owner))this.h.render();}}
 async create(form){if(this.busy)return;const owner=this.h.owner(),pending={};this.pending=pending;this.busy=true;this.error='';const data=new FormData(form);this.draft={name:String(data.get('name')),expires:String(data.get('expires')),profiles:data.getAll('profile'),operations:data.getAll('operation'),mcp:String(data.get('mcp')||'')};this.h.render();
 try{
  const saved=await this.client.call('/model-api/connections',{method:'POST',body:{operation_id:operationKey(),name:String(data.get('name')),profiles:data.getAll('profile'),operations:data.getAll('operation'),expires_seconds:Number(data.get('expires'))}});
  if(!this.h.owns(owner)||this.pending!==pending)return;
  const mcp=String(data.get('mcp')||''),config=await this.client.call('/model-api/connections/'+saved.id+'/config'+(mcp?'?mcp_connection='+encodeURIComponent(mcp):''));
  if(!this.h.owns(owner)||this.pending!==pending)return;this.newConfig=config;await this.enter();
 }catch(error){if(this.h.owns(owner)&&this.pending===pending&&!this.client.isSessionLoss(error))this.error=error.publicMessage||'The connection was not confirmed. Check its saved status before trying again.';}
 finally{if(this.pending===pending){this.pending=null;this.busy=false;if(this.h.owns(owner))this.h.render();}}}
 async action(action,id){const owner=this.h.owner();if(action==='hide'){this.newConfig=null;this.h.render();return;}if(this.busy)return;
 try{
  if(action==='copy-python'&&this.newConfig)await navigator.clipboard.writeText(this.newConfig.python);
  if(action==='copy-openclaw'&&this.newConfig?.openclaw)await navigator.clipboard.writeText(JSON.stringify(this.newConfig.openclaw,null,2));
  if(action==='revoke'){await this.client.call('/model-api/connections/'+id+'/revoke',{method:'POST',body:{operation_id:operationKey()}});if(!this.h.owns(owner))return;this.newConfig=null;await this.enter();}
 }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'The model API action could not be completed.';this.h.render();}}}
 page(){return `<section class="local-card"><h2>Local model API</h2><p>OpenAI-compatible text chat, streaming, function-call proposals, JSON object schemas and embeddings over loopback. Functions and Agents use a separate scoped MCP connection. Tools returned by this API are data; this API does not execute them.</p>${this.error?`<p role="alert">${e(this.error)}</p>`:''}<form id="model-api-create" class="local-form"><label>Connection name<input name="name" required maxlength="100" value="${e(this.draft.name)}" placeholder="My local AI client"></label><label>Expires after<select name="expires"><option value="3600" ${this.draft.expires==='3600'?'selected':''}>1 hour</option><option value="86400" ${this.draft.expires==='86400'?'selected':''}>24 hours</option></select></label><fieldset><legend>Ready models</legend>${this.models.map(m=>`<label class="agent-choice"><input type="checkbox" name="profile" value="${e(m.id)}" ${this.draft.profiles.includes(m.id)?'checked':''}>${e(m.title)} · Ready</label>`).join('')||'<p>Verify and set up a model in Library → Models first. Creating a connection never downloads models.</p>'}</fieldset><fieldset><legend>Allowed operations</legend><label class="agent-choice"><input type="checkbox" name="operation" value="chat" ${this.draft.operations.includes('chat')?'checked':''}>Chat completions</label><label class="agent-choice"><input type="checkbox" name="operation" value="embeddings" ${this.draft.operations.includes('embeddings')?'checked':''}>Embeddings</label></fieldset><label>Include an existing MCP connection in OpenClaw configuration<select name="mcp"><option value="">Models only</option>${this.mcp.map(c=>`<option value="${e(c.id)}" ${this.draft.mcp===c.id?'selected':''}>${e(c.name)}</option>`).join('')}</select></label><p>Combining configurations adds no new permissions. The two tokens retain their own scopes, expiry and revocation.</p><button class="button primary" ${this.busy||!this.models.length?'disabled':''}>Create model API connection</button></form>${this.newConfig?`<section aria-label="Model API configuration"><h3>Save this configuration now</h3><p>This private view contains bearer tokens. It disappears when closed or when you leave. Keep Personal running.</p><h4>Official Python SDK</h4><pre class="local-text">${e(this.newConfig.python)}</pre>${this.newConfig.openclaw?`<h4>OpenClaw</h4><pre class="local-text">${e(JSON.stringify(this.newConfig.openclaw,null,2))}</pre>`:"<p>No ready chat model in this scope. OpenClaw model configuration is unavailable; embeddings remain available through the Python API.</p>"}<p>${e(this.newConfig.note)}</p><button class="button secondary" data-registry-mcp="api-copy-python">Copy Python example</button>${this.newConfig.openclaw?'<button class="button secondary" data-registry-mcp="api-copy-openclaw">Copy OpenClaw configuration</button>':''}<button class="button secondary" data-registry-mcp="api-hide">Close configuration</button></section>`:''}<h3>Model API connections</h3><ul>${this.connections.map(c=>`<li>${e(c.name)} · ${c.revoked?'Revoked':c.expires_at*1000<=Date.now()?'Expired':'Active'} · ${e(new Date(c.expires_at*1000).toLocaleString('en-US'))}<details><summary>Scope</summary><p>${e(c.profiles.join(', '))} · ${e(c.operations.join(', '))}</p></details>${!c.revoked?`<button class="button secondary" data-registry-mcp="api-revoke" data-id="${e(c.id)}">Revoke</button>`:''}</li>`).join('')||'<li>No model API connections yet.</li>'}</ul><p>Revocation and expiry cancel accepted inference. Memory and slots remain accounted until native END. Up to 8 active requests per connection, 64 total; unknown END keeps its place. No browser CORS or remote listening.</p><a href="#library/models">Open Models</a></section>`;}
}
