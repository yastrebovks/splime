import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {ui} from './ui-copy.js';

const text=key=>e(ui(key));
const proxy='/experience/proxy';
const describe={
 mcp_response:'Unexpected MCP server response.',
 mcp_unavailable:'Could not verify the MCP tools. Check the URL and access token.',
 mcp_url:'Use HTTPS or local HTTP without credentials, query or fragment.',
 mcp_auth:'The server refused access. Check the token.',
 mcp_changed:'MCP settings changed. Reload before saving.',
 mcp_invalid:'Check the MCP name, address and credentials.',
 mcp_busy:'Wait for active tool calls before changing the connection.',
 proxy_unavailable:'No SOCKS5 response. Check the port and authentication mode.',
 proxy_changed:'Proxy settings changed in another tab. Reload before saving.',
 proxy_invalid:'Choose a local address and a port from 1 to 65535.'
};
export class Network {
 constructor(client,render){this.client=client;this.render=render;this.reset();}
 reset(){
  this.seq=(this.seq||0)+1;this.busy=false;this.current=null;
  this.notice=this.error='';this.draft={};this.route='';this.removeId=null;
  this.conflict=false;this.tokenTarget=null;
 }
 async enter(route){
  this.reset();this.route=route;
  await this.action('reload');
 }
 input(field){
  const key=field.dataset.networkField;
  if(!key)return false;
  // A secret lives only in the visible control. Bind it to the exact endpoint,
  // never to a shared form draft or a future render of the page.
  if(key==='token')this.tokenTarget=field.value?this.control('url')?.value.trim():null;
  else this.draft[key]=field.type==='checkbox'?field.checked:field.value;
  if(!this.conflict&&(this.notice||this.error)){
   this.notice=this.error='';
   const label=document.querySelector('.network-settings [role=status]');
   if(label)label.textContent='';
   document.querySelector('.network-settings [role=alert]')?.remove();
  }
  if(key==='url'&&this.tokenTarget!==null&&field.value.trim()!==this.tokenTarget){
   this.clearToken();
   this.notice='Address changed. Enter a token for this address if required.';
   const label=document.querySelector('.network-settings [role=status]');
   if(label)label.textContent=ui(this.notice);
  }
  if(this.route==='proxy'){
   const dirty=this.draft.host!==this.current.host||Number(this.draft.port)!==this.current.port||this.draft.enabled!==this.current.enabled;
   const marker=document.getElementById('proxy-unsaved');
   if(marker)marker.hidden=!dirty;
  }
  return true;
 }
 control(key){return document.querySelector('.network-settings [data-network-field="'+key+'"]');}
 clearToken(){
  const field=this.control('token');
  this.tokenTarget=null;
  if(!field?.value)return false;
  field.value='';
  return true;
 }
 async action(action,id){
  if(this.busy)return;
  if(action==='review-remove'||action==='keep'){
   if(this.clearToken())this.notice='Token cleared. Enter it again before connecting.';
   this.removeId=action==='keep'?null:id;this.render();
   const key=this.removeId?'keep':'review-remove';
   Array.from(document.querySelectorAll('[data-network="'+key+'"]')).find(el=>el.dataset.id===id)?.focus();
   return;
  }
  if(action==='remove'&&this.removeId!==id)return;
  this.removeId=null;
  const seq=++this.seq;
  const reload=action==='reload';
  const isProxy=this.route==='proxy';
  const port=Number(this.draft.port);
  if(!reload&&isProxy&&(!Number.isInteger(port)||port<1||port>65535)){
   this.error=describe.proxy_invalid;this.notice='';this.render();document.getElementById('proxy-port')?.focus();return;
  }
  if(!reload&&this.conflict)return;
  const old=this.current;
  const body=isProxy?{...this.draft,port,action}:this.command(action,id);
  const cleared=!isProxy&&this.clearToken();
  if(action==='add'&&body.token&&body.sentTo!==body.url){
   this.error='Address changed. Enter a token for this address if required.';
   this.render();this.control('token')?.focus();return;
  }
  if(action==='add')delete body.sentTo;
  this.error=this.notice='';this.busy=true;this.render();
  try{
   const response=await this.client.call(isProxy?proxy:'/experience/external-mcp',reload?{}:{method:'POST',body});
   if(seq!==this.seq)return;
   if(action==='test')this.notice='SOCKS5 answered locally. No external site was contacted.';
   else {
    this.current=response;
    if(isProxy){
     const next={...response};
     if(reload&&old){
      // Keep only the fields this tab changed. The owner still has to save.
      for(const key of ['enabled','host','port']){
       const current=key==='port'?Number(this.draft[key]):this.draft[key];
       if(current!==old[key])next[key]=this.draft[key];
      }
      this.notice='Saved settings refreshed. Review your edits before saving.';
     }
     this.draft=next;
    }else if(action==='add')this.draft={};
    this.conflict=false;
    if(!reload)this.notice=isProxy?'Saved. New connections use these settings.':'Connections updated';
    if(cleared&&action!=='add')this.notice='Token cleared. Enter it again before connecting.';
   }
  }catch(err){
   if(seq!==this.seq)return;
   this.conflict=this.conflict||['proxy_changed','mcp_changed'].includes(err.code);
   this.error=describe[err.code]||'Could not update connections. Check the settings and try again.';
   if(cleared)this.notice='Token cleared. Enter it again before connecting.';
  }finally{
   if(seq===this.seq){
    this.busy=false;this.render();
    if(this.error)document.querySelector('.network-settings [role=alert]')?.focus();
   }
  }
 }
 page(){
  const state=this.current;
  return `<section class="local-card network-settings" aria-busy="${this.busy}">
   ${this.error?`<p tabindex="-1" role="alert">${text(this.error)}</p>`:''}
   <div role="status" aria-live="polite">${text(this.busy?'Checking…':this.notice)}</div>
   ${!state||this.conflict?`<button class="button secondary" data-network="reload" ${this.busy?'disabled':''}>${text(this.conflict?'Refresh saved settings':'Reload')}</button>`:''}
   ${!state?'':`<fieldset class="network-fields network-layout" ${this.busy||this.conflict?'disabled':''}>${this.route==='proxy'?this.proxyForm():this.mcpForm()}</fieldset>`}
  </section>`;
 }
 command(action,id){
  const revision=this.current?.revision;
  if(action==='add'){
   const name=this.control('name').value.trim(),url=this.control('url').value.trim();
   return {action,name,url,token:this.control('token').value,revision,sentTo:this.tokenTarget};
  }
  const [server,tool]=(id||'').split('/');
  return {action,id:server,tool,revision};
 }
 mcpForm(){
  const rows=this.current.servers;
  const button=(action,id,key)=>`<button class="button secondary" type="button" data-network="${action}" data-id="${e(id)}">${text(key)}</button>`;
  return `<legend>${text('External MCP tools')}</legend>
    <p>${text('Only enabled tools appear in Studio and the Agent editor. Every call needs your approval. Tools are never shared with incoming MCP clients.')}</p>
    <a href="#settings/proxy">${text('Proxy')}</a>
    ${rows.map(server=>`<article class="network-server">
      <h3>${e(server.name)}</h3><p>${e(server.url)} · ${e(server.protocol)} · ${server.authenticated?text('Bearer token'):text('No token')}</p>
      <div class="local-actions">${button('refresh',server.id,'Refresh tools')}${button('review-remove',server.id,'Disconnect')}</div>
      ${this.removeId===server.id?`<div role="group" class="local-actions"><strong>${text('Disconnect this server and revoke its tools?')}</strong>${button('keep',server.id,'Cancel')}${button('remove',server.id,'Disconnect')}</div>`:''}
      <p>${text('Enabled')} · ${server.tools.filter(t=>t.enabled).length} / ${server.tools.length}</p>
      ${server.tools.map(tool=>`<div class="network-tool"><details><summary>${e(tool.name)} · ${text(!tool.supported?'Unsupported schema':tool.changed?'Schema changed':tool.enabled?'Enabled':'Disabled')}</summary>
      <p>${text('Server description')} · ${e(tool.description)}</p>
      ${tool.supported?`<pre>${e(JSON.stringify({inputSchema:tool.inputs,outputSchema:tool.output},null,2))}</pre>`:''}</details>
      ${tool.supported?button(tool.enabled?'revoke':'allow',server.id+'/'+tool.id,tool.enabled?'Revoke access':'Enable tool'):''}</div>`).join('')}
    </article>`).join('')}
    <h3>${text('Connect a server')}</h3>
    <p>Streamable HTTP · ${text('Use HTTPS or local HTTP without credentials, query or fragment.')}</p>
    <div class="local-form">
     <label>${text('Name')}<input data-network-field="name" maxlength="64" value="${e(this.draft.name||'')}"></label>
     <label>${interfaceText("URL")}<input type="url" autocomplete="off" data-network-field="url" placeholder="https://example.org/mcp" value="${e(this.draft.url||'')}"></label>
     <label>${text('Bearer token')} · ${text('Optional')}<input type="password" autocomplete="new-password" data-network-field="token"  maxlength="4096"></label>
    </div>
    <p>${text('Discovery sends the token to this address. It does not run tools.')} ${text('Editing the address clears the token.')}</p>
    <div class="local-actions"><button class="button primary" data-network="add">${text('Connect and list tools')}</button><a href="#settings/integrations">${text('Integrations')}</a></div>`;
 }
 proxyForm(){
  const {enabled,host,port}=this.draft;
  const dirty=host!==this.current.host||Number(port)!==this.current.port||enabled!==this.current.enabled;
  return `<legend>SOCKS5</legend>
    <div class="network-state"><span>${text('Currently saved')} · ${text(this.current.enabled?'Enabled':'Disabled')}${' · '+e(this.current.host)+' · '+e(this.current.port)}</span>
      <strong id="proxy-unsaved" ${dirty?'':'hidden'}>${text('Unsaved changes')}</strong></div>
    <p>${text('Route remote model requests and external MCP calls through a proxy on this computer.')}</p>
    <label class="network-opt"><input type="checkbox" data-network-field="enabled" ${enabled?'checked':''}>${text('Use local SOCKS5 proxy')}</label>
    <div class="local-form">
     <label>${text('Local address')}<select data-network-field="host">${['127.0.0.1','::1'].map(v=>`<option ${host===v?'selected':''}>${v}</option>`).join('')}</select></label>
     <label>${text('Port')}<input id="proxy-port" type="number" min="1" max="65535" required inputmode="numeric" data-network-field="port" value="${e(port)}"></label>
    </div>
    <p>${text('No proxy login is required. The proxy resolves remote names. If it is unreachable, these requests stop.')}</p>
    <p>${text('Local services, downloads, Fleet and user code keep their own network settings.')}</p>
    <div class="local-actions"><button class="button secondary" data-network="test">${text('Test proxy')}</button><button class="button primary" data-network="save">${text('Save')}</button></div>`;
 }
}
