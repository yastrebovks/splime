/** Presentation only: use the runtime's existing total-capacity assessment. */
export const downloadSize=m=>m.files?.length?m.files.reduce((sum,f)=>sum+Number(f.bytes||0),0):Number(m.bytes||0);
export function modelList(entries,{model_sort='size_asc',hide_unfit=false}={}){
 const selectable=entries.filter(m=>!m.legacy&&(m.origin==='imported'||m.downloadable!==false||['ready','in_cache'].includes(m.state)));
 const visible=selectable.filter(m=>!hide_unfit||m.origin==='imported'||['ready','in_cache','downloading','verifying','setting_up','paused'].includes(m.state)||m.fit?.capacity?.status!=="Won't fit on this computer");
 visible.sort((a,b)=>(downloadSize(a)-downloadSize(b))*(model_sort==='size_desc'?-1:1)||String(a.title).localeCompare(String(b.title),'en'));
 return {entries:visible,hidden:selectable.length-visible.length};
}
