/** Shared native file control. Labels, keyboard and chooser stay browser-owned. */
export const filePicker=attributes=>{const id=attributes.match(/\bid="([^"]+)"/)?.[1];return `<span class="personal-file-picker" ${id?`data-render-key="picker-${id}"`:''}><input type="file" ${attributes}></span>`;};
export function syncFilePickers(root){for(const input of root.querySelectorAll('input[type=file]')){const files=Array.from(input.files||[]);if(files.length)input.title=files.map(file=>file.name).join(', ');}}
