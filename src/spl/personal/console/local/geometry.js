/** Readable native controls; no value changes, layout timer, or network reads. */
export function syncControlGeometry(root){
 for(const block of root.querySelectorAll('pre:not([tabindex])')){
  block.setAttribute('tabindex','0');
 }
 for(const region of root.querySelectorAll('.personal-table-wrap,.local-table-scroll,.local-table-scroll13')){
  if(!region.hasAttribute('tabindex'))region.setAttribute('tabindex','0');
  if(!region.hasAttribute('role'))region.setAttribute('role','region');
  if(!region.hasAttribute('aria-label')){const table=region.querySelector('table');region.setAttribute('aria-label',table?.getAttribute('aria-label')||table?.querySelector('caption')?.textContent||'Table · scroll for more columns');}
 }
 for(const select of root.querySelectorAll('select:not([multiple]):not([size])')){
  const text=select.selectedOptions?.[0]?.textContent||'',parent=select.parentElement;if(!parent)continue;
  let full=select.nextElementSibling?.classList.contains('personal-selected-value')?select.nextElementSibling:null;
  // Native option menus retain the exact value. Long closed labels also remain readable on touch.
  if(text.length>60&&!full){full=document.createElement('small');full.className='personal-selected-value';full.setAttribute('aria-hidden','true');select.after(full);}
  if(full){full.textContent=text;full.hidden=text.length<=60;}
 }
}
