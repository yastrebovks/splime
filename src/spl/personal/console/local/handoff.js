/** Fragment never travels in HTTP; erase it before any probe or navigation. */
export function takeHandoff(location,history){
 const match=String(location.hash||'').match(/^#signin=([0-9]{8})$/);
 if(!match)return null;
 history.replaceState(null,'',location.pathname+location.search+'#home');
 return match[1];
}
