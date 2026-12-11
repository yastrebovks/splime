/** DOM textareas normalize CRLF. Keep unchanged bytes and pasted line endings. */
export const normalizedText=text=>String(text).replace(/\r\n?/g,'\n');
export function sourceOffset(text,offset){let i=0,n=0;while(i<text.length&&n<offset){if(text[i]==='\r'&&text[i+1]==='\n')i++;i++;n++;}return i;}
export function editedText(previous,display){previous=String(previous??'');const before=normalizedText(previous);if(before===display)return previous;
 let start=0,end=0;while(start<before.length&&start<display.length&&before[start]===display[start])start++;
 while(end<before.length-start&&end<display.length-start&&before[before.length-1-end]===display[display.length-1-end])end++;
 const newline=previous.includes('\r\n')&&!previous.replaceAll('\r\n','').includes('\n')?'\r\n':'\n';
 return previous.slice(0,sourceOffset(previous,start))+display.slice(start,display.length-end).replaceAll('\n',newline)+previous.slice(sourceOffset(previous,before.length-end));
}
export function pastedText(previous,start,end,text){return previous.slice(0,sourceOffset(previous,start))+text+previous.slice(sourceOffset(previous,end));}
