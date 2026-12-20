/** Shared native file control. Labels, keyboard and chooser stay browser-owned. */
export const filePicker=attributes=>{const id=attributes.match(/\bid="([^"]+)"/)?.[1];return `<span class="personal-file-picker" ${id?`data-render-key="picker-${id}"`:''}><input type="file" ${attributes}></span>`;};
export function syncFilePickers(root){for(const input of root.querySelectorAll('input[type=file]')){
 const files=Array.from(input.files||[]),names=files.map(file=>file.name).join(', ');input.title=names;
 const picker=input.closest?.('.personal-file-picker');if(!picker)continue;
 let name=picker.querySelector('.personal-file-name');if(!name){name=document.createElement('span');name.className='personal-file-name';name.setAttribute('aria-live','polite');picker.append(name);}
 name.textContent=names;name.hidden=!names;
}}
