import {t} from './studio-messages.js';
/** Feedback is scoped to one rendered chat and exact message/code action. */
export class ChatFeedback {
 constructor(screen){this.screen=screen;this.records=new Map();this.epoch=0;this.notice='';this.failed=false;}
 state(key){return this.records.get(key)?.state||'';}
 retire(){this.epoch++;for(const row of this.records.values())clearTimeout(row.timer);this.records.clear();this.notice='';this.failed=false;}
 async copy(key,text){
  const s=this.screen,chat=s.current?.id,owner=s.h.owner(),epoch=this.epoch,old=this.records.get(key),row={state:'pending'};clearTimeout(old?.timer);this.records.set(key,row);this.latest=row;
  const valid=()=>epoch===this.epoch&&s.current?.id===chat&&s.h.owns(owner)&&this.records.get(key)===row;
  try{await navigator.clipboard.writeText(text);if(!valid())return;row.state='success';if(this.latest===row){this.notice=t('chat.copied');this.failed=false;}}
  catch(error){if(!valid())return;row.state='error';if(this.latest===row){this.notice=t('chat.copyFailed');this.failed=true;}}
  if(!valid())return;s.h.render();row.timer=setTimeout(()=>{if(!valid())return;this.records.delete(key);if(this.latest===row)this.notice='';s.h.render();},2400);
 }
}
