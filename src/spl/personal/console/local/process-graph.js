/** Safe Personal projection of the canonical process plan.
 * Layout constants, dependency layers and orthogonal port paths reuse the
 * dependency-free Notebook renderer in spl/pipeline_widget.py. The main Console
 * renderer imports its own icons, formatters and ELK worker/vendor bundle;
 * Notebook HTML embeds script. Neither is a safe drop-in Personal component.
 * This module consumes the existing plan; it never invents executable nodes.
 */
import {escapeText as e} from './client.js';
const WIDTH=292,ROW=28,PORT_Y=76,GAP=166,ROW_GAP=72,PADDING=72;
export const clampScale=n=>Number.isFinite(n)?Math.min(1.8,Math.max(.52,n)):1;
const text=v=>String(v??'').replaceAll('_',' ');
const stable=x=>JSON.stringify(x,Object.keys(x||{}).sort());
export function graphChanges(before,after){
 const old=new Map((before?.steps||[]).map(s=>[s.id,s])),now=new Map((after?.steps||[]).map(s=>[s.id,s]));
 const added=[...now.keys()].filter(k=>!old.has(k)),removed=[...old.keys()].filter(k=>!now.has(k));
 const changed=[...now.keys()].filter(k=>old.has(k)&&JSON.stringify(old.get(k))!==JSON.stringify(now.get(k)));
 const inputsChanged=JSON.stringify(before?.fields)!==JSON.stringify(after?.fields),budgetsChanged=JSON.stringify(before?.budgets)!==JSON.stringify(after?.budgets);
 const affected=new Set([...added,...removed,...changed,...(inputsChanged?[...now.keys()]:[])]);
 let grew=true;while(grew){grew=false;for(const s of after?.steps||[]){if(affected.has(s.id))continue;const deps=[...Object.values(s.bindings||{}),s.when].filter(Boolean).map(b=>b.step?.id);if(deps.some(k=>affected.has(k))){affected.add(s.id);grew=true;}}}
 return {added,removed,changed,affected:[...affected],inputsChanged,budgetsChanged,outputsChanged:JSON.stringify(before?.outputs)!==JSON.stringify(after?.outputs)};
}
export function processGraphModel({graph,validation,run,definitions=()=>({}),snapshot=false,dirty=false,stale=[]}={}){
 const accepted=snapshot&&run?.snapshot?.expanded_graph,validated=!dirty&&validation?.expanded_graph;
 const source=accepted||validated||graph||{steps:[],fields:[],outputs:{}};
 const provenance=accepted?Object.fromEntries(Object.entries(run.snapshot.process_steps||{}).map(([id,v])=>[id,v.provenance])):validation?.provenance||{};
 const operations=accepted?Object.fromEntries(Object.entries(run.snapshot.process_steps||{}).map(([id,v])=>[id,v.operation])):Object.fromEntries((validation?.requirements||[]).map(r=>[r.step,r.operation]));
 const saved=new Map((run?.steps||[]).map(s=>[s.id,s])),nodes=[],links=[];
 const add=(id,name,kind,inputs,outputs,extra={})=>nodes.push({id,name,kind,inputs,outputs,width:WIDTH,height:Math.max(132,PORT_Y+Math.max(inputs.length,outputs.length)*ROW+36),...extra});
 for(const f of source.fields||[])add('$input:'+f.id,f.label||f.id,'public input',[],[f.id],{field:f,state:'input'});
 for(const step of source.steps||[]){const operation=operations[step.id]||definitions(step)||{},fact=saved.get(step.id);const inputs=Object.keys(operation.inputs?.properties||step.bindings||{}),outputs=Object.keys(operation.outputs||{});
  const instance=provenance[step.id]?.definitions?.at(-1)?.instance;
  add(step.id,(operation.name||step.id)+(instance?' · '+instance.replaceAll('__',' / '):''),step.kind,inputs,outputs,{step,operation,provenance:provenance[step.id],fact,state:fact?.state||'draft',stale:stale.includes(step.id)||stale.some(s=>step.id.startsWith(s+'__')),expanded:!!(accepted||validated)});
 }
 for(const [name,spec] of Object.entries(source.outputs||{}))add('$output:'+name,name,'public output',[name],[],{output:spec,state:'output'});
 const connect=(binding,target,port,condition=false)=>{if(binding?.step)links.push({source:binding.step.id,sourcePort:binding.step.output||'result',target,targetPort:port,condition});else if(binding?.field)links.push({source:'$input:'+binding.field,sourcePort:binding.field,target,targetPort:port,condition});};
 for(const step of source.steps||[]){for(const [port,binding] of Object.entries(step.bindings||{}))connect(binding,step.id,port);if(step.when)connect(step.when,step.id,'when',true);}
 for(const [name,spec] of Object.entries(source.outputs||{}))connect(spec.binding,'$output:'+name,name);
 const byId=new Map(nodes.map(n=>[n.id,n])),layers=new Map(nodes.map(n=>[n.id,0]));
 // A draft can be incomplete/cyclic. Keep it visible, with a bounded layout;
 // only the canonical service validator can certify an executable plan.
 for(let pass=0;pass<nodes.length;pass++){let changed=false;for(const link of links){if(!byId.has(link.source)||!byId.has(link.target))continue;const next=Math.min(nodes.length,(layers.get(link.source)||0)+1);if((layers.get(link.target)||0)<next){layers.set(link.target,next);changed=true;}}if(!changed)break;}
 const rows=new Map();let width=WIDTH+2*PADDING,height=200;
 for(const node of nodes){const layer=layers.get(node.id)||0;node.x=PADDING+layer*(WIDTH+GAP);node.y=rows.get(layer)||PADDING;rows.set(layer,node.y+node.height+ROW_GAP);width=Math.max(width,node.x+WIDTH+PADDING);height=Math.max(height,node.y+node.height+PADDING);}
 for(const link of links){const a=byId.get(link.source),b=byId.get(link.target);if(!a||!b){link.missing=true;continue;}const x=a.x+WIDTH,y=a.y+PORT_Y+Math.max(0,a.outputs.indexOf(link.sourcePort))*ROW,xx=b.x,yy=b.y+PORT_Y+Math.max(0,b.inputs.indexOf(link.targetPort))*ROW,mid=Math.max(x+62,Math.round((x+xx)/2));link.path=`M ${x} ${y} L ${mid} ${y} L ${mid} ${yy} L ${xx} ${yy}`;}
 return {nodes,links,width,height,source,provenance,validated:!!(accepted||validated),snapshot:!!accepted,executionMode:'sequential dependency order'};
}
export function graphView(model,{selected,scale=1}={}){
 const zoom=clampScale(scale),tool=(id,name)=>`<button type="button" class="button secondary" data-process="${id}" title="${name}" aria-label="${name}">${name}</button>`;
 return `<section class="local-card process-graph" aria-label="Process graph"><div class="local-actions"><h2>Process graph</h2><span>${model.snapshot?'Accepted run snapshot':model.validated?'Validated draft plan':'Unvalidated draft overview'}</span></div><p>Sequential dependency order. Functions are single operations; their internal code is not shown as separate work.</p><div class="process-graph-tools" role="toolbar" aria-label="Graph view controls">${tool('graph-zoom-out','Zoom out')}${tool('graph-fit','Overview')}${tool('graph-zoom-in','Zoom in')}${tool('graph-left','Pan left')}${tool('graph-right','Pan right')}${tool('graph-up','Pan up')}${tool('graph-down','Pan down')}<output aria-live="polite">${Math.round(zoom*100)}%</output></div><svg class="process-graph-overview" viewBox="0 0 ${model.width} ${model.height}" role="img" aria-label="Whole process overview. Select steps from the accessible list below.">${model.links.filter(l=>l.path).map(l=>`<path d="${l.path}" fill="none" class="process-graph-edge"/>`).join('')}${model.nodes.map(n=>`<rect x="${n.x}" y="${n.y}" width="${n.width}" height="${n.height}" class="${n.id===selected?'selected':''}"><title>${e(n.name)}</title></rect>`).join('')}</svg><div class="process-graph-viewport" role="region" tabindex="0" aria-label="Graph canvas. Use the step list to select a step; arrow keys scroll the canvas."><div class="process-graph-scaled"><div class="process-graph-stage"><svg class="process-graph-edges" width="${model.width}" height="${model.height}" aria-hidden="true">${model.links.filter(l=>l.path).map(l=>`<path d="${l.path}" fill="none" class="process-graph-edge ${l.condition?'condition':''}" data-from="${e(l.source)}" data-to="${e(l.target)}"><title>${e(l.source+' · '+l.sourcePort+' → '+l.target+' · '+l.targetPort)}</title></path>`).join('')}</svg>${model.nodes.map(n=>`<button type="button" class="process-graph-node ${n.id===selected?'selected':''} ${n.stale?'stale':''}" data-process="select-node" data-id="${e(n.id)}" aria-pressed="${n.id===selected}" title="Inspect ${e(n.name)}"><span class="process-node-kind">${e(text(n.kind))}${n.expanded&&n.id.includes('__')?' · included instance':''}</span><strong>${e(n.name)}</strong><span class="process-node-state">${e(text(n.state))}${n.stale?' · stale':''}</span><span class="process-node-ports"><span>${n.inputs.map(p=>`<span title="Input ${e(p)}">← ${e(p)}</span>`).join('')}</span><span>${n.outputs.map(p=>`<span title="Output ${e(p)}">${e(p)} →</span>`).join('')}</span></span></button>`).join('')}</div></div></div><details class="process-edge-list"><summary>Connections (${model.links.length})</summary><ul>${model.links.map(l=>`<li>${e(l.source+' · '+l.sourcePort+' → '+l.target+' · '+l.targetPort)}${l.condition?' · condition':''}${l.missing?' · producer unavailable':''}</li>`).join('')}</ul></details><ol class="process-graph-list" aria-label="Process steps">${model.nodes.map(n=>`<li><button type="button" class="button secondary" data-process="select-node" data-id="${e(n.id)}" aria-pressed="${n.id===selected}">${e(n.name)} · ${e(text(n.state))}${n.stale?' · stale':''}</button></li>`).join('')}</ol></section>`;
}
/** Apply only canonical numeric geometry after each DOM patch. Inline HTML
 * style attributes are forbidden by Personal's unchanged CSP. No source data
 * or artifact-supplied CSS is interpreted here. */
export function syncGraphGeometry(root,model,scale=1){
 const graph=root?.querySelector?.('.process-graph'),valid=n=>typeof n==='number'&&Number.isFinite(n)&&n>=0;
 if(!graph||!valid(model?.width)||!valid(model?.height))return;
 const scaled=graph.querySelector('.process-graph-scaled'),stage=graph.querySelector('.process-graph-stage'),zoom=clampScale(scale);
 if(!scaled||!stage)return;
 scaled.style.width=model.width*zoom+'px';scaled.style.height=model.height*zoom+'px';
 stage.style.width=model.width+'px';stage.style.height=model.height+'px';
 stage.style.transform='scale('+zoom+')';stage.style.transformOrigin='0 0';
 const nodes=new Map(model.nodes.map(node=>[node.id,node]));
 for(const element of graph.querySelectorAll('.process-graph-node')){
  const node=nodes.get(element.dataset.id);
  if(!node||![node.x,node.y,node.width,node.height].every(valid))continue;
  element.style.left=node.x+'px';element.style.top=node.y+'px';
  element.style.width=node.width+'px';element.style.minHeight=node.height+'px';
 }
}
export function diffView(diff){
 const names=(items,empty)=>items.length?items.map(n=>`<li>${e(n)}</li>`).join(''):`<li>${empty}</li>`;
 return `<section class="local-message process-diff" aria-label="Proposed changes"><h3>Review changes before accepting</h3><p>The draft proposal does not change a saved version or an accepted run.</p><div class="process-diff-groups"><section><h4>Added</h4><ul>${names(diff.added,'No added steps')}</ul></section><section><h4>Changed</h4><ul>${names(diff.changed,'No changed steps')}</ul></section><section><h4>Removed</h4><ul>${names(diff.removed,'No removed steps')}</ul></section></div><p>Results affected: ${e(diff.affected.join(', ')||'none')}. ${diff.inputsChanged?'Public inputs change. ':''}${diff.outputsChanged?'Public outputs change. ':''}${diff.budgetsChanged?'Budgets change. ':''}Historical results remain available.</p></section>`;
}
