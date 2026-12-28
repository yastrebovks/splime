import {ui as interfaceText} from './ui-copy.js';
import {chatButton} from './chat-controls.js';
import {t} from './studio-messages.js';
import {escapeText as e} from './client.js';
function inline(text){
 return String(text).split(/(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g).map(x=>{
  if(x.startsWith('`'))return `<code>${e(x.slice(1,-1))}</code>`;
  if(x.startsWith('**'))return `<strong>${e(x.slice(2,-2))}</strong>`;
  const link=x.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
  return link?`<a href="${e(link[2])}" rel="noreferrer noopener" target="_blank">${e(link[1])}</a>`:e(x);
 }).join('');
}
function cells(line){
 let text=line.trim();if(text.startsWith('|'))text=text.slice(1);if(text.endsWith('|')&&!text.endsWith('\\|'))text=text.slice(0,-1);
 const values=[];let value='',code=false;
 for(let i=0;i<text.length;i++){const c=text[i];if(c==='\\'&&text[i+1]==='|'){value+='|';i++;continue;}if(c==='`')code=!code;if(c==='|'&&!code){values.push(value.trim());value='';}else value+=c;}
 values.push(value.trim());return values;
}
function blocks(text){
 const lines=text.split('\n'),out=[];
 for(let i=0;i<lines.length;i++){
  const line=lines[i],head=cells(line),rule=i+1<lines.length?cells(lines[i+1]):[];
  if(line.includes('|')&&rule.length===head.length&&rule.every(cell=>/^:?-{3,}:?$/.test(cell))){
   const align=rule.map(cell=>cell.startsWith(':')&&cell.endsWith(':')?'center':cell.endsWith(':')?'right':'left');
   const row=(values,tag)=>'<tr>'+head.map((_,n)=>`<${tag} class="align-${align[n]}">${inline(values[n]||'')}</${tag}>`).join('')+'</tr>';
   const rows=[];i++;while(i+1<lines.length&&lines[i+1].trim()&&lines[i+1].includes('|'))rows.push(row(cells(lines[++i]),'td'));
   out.push(`<div class="chat-table-scroll" tabindex="0" role="region" aria-label="${interfaceText("Response table")}"><table><thead>${row(head,'th')}</thead><tbody>${rows.join('')}</tbody></table></div>`);continue;
  }
  const h=line.match(/^(#{1,4})\s+(.*)/);if(h){out.push(`<h${Math.min(6,h[1].length+2)}>${inline(h[2])}</h${Math.min(6,h[1].length+2)}>`);continue;}
  if(/^[-*] /.test(line)){out.push(`<p class="chat-list-item">• ${inline(line.slice(2))}</p>`);continue;}
  if(line.startsWith('> ')){out.push(`<blockquote>${inline(line.slice(2))}</blockquote>`);continue;}
  out.push(line?`<p>${inline(line)}</p>`:'');
 }
 return out.join('');
}
export function markdown(text,{key='standalone',feedback}={}){
 const parts=String(text||'').split(/```[^\n]*\n([\s\S]*?)(?:```|$)/g);
 return parts.map((part,i)=>i%2?`<div class="chat-code"><pre tabindex="0" aria-label="${interfaceText("Code block")}"><code>${e(part)}</code></pre>${chatButton('copy-code',t('chat.copyCode'),'','data-copy-key="'+e(key+':code:'+i)+'"',feedback?.state(key+':code:'+i))}</div>`:blocks(part)).join('');
}
