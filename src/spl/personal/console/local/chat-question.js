import {controlLocale,translated} from './ui-copy.js';
import {escapeText as e,operationKey} from './client.js';
import {stopControl} from './chat-queue.js';

export const language=c=>controlLocale(c?.dialogue?.response_language||c?.ui_locale||
 (c?.backend&&!c?.task&&!c?.messages?.length?'en':globalThis.document?.documentElement?.lang||'en'));
const german={'The model will reload on your next message.':'Das Modell wird für die nächste Nachricht neu geladen.','Withdraw edit':'Änderung zurückziehen','Enter an answer up to 8192 bytes.':'Antwort mit höchstens 8192 Byte eingeben.','Your answer is needed':'Ihre Antwort ist gefragt','Answer the question':'Frage beantworten','Write your answer…':'Antwort schreiben…','An answer grants no permissions':'Eine Antwort erteilt keine Berechtigungen','Send answer':'Antwort senden','Sending…':'Wird gesendet…','Retry planning':'Planung wiederholen','Change model':'Modell wechseln','More actions':'Weitere Aktionen','Cancel':'Abbrechen','Edit requirements':'Bedingungen ändern','Could not prepare a plan':'Planung fehlgeschlagen','The model returned an invalid plan.':'Das Modell hat einen ungültigen Plan gesendet.','Your answers are saved. ':'Ihre Antworten wurden gespeichert. ','No calculations ran.':'Keine Berechnungen ausgeführt.','Current model':'Aktuelles Modell','Saved the goal':'Ziel gespeichert','Details':'Details','files':'Dateien','answers':'Antworten','edits':'Änderungen','New task':'Neue Aufgabe','Write a message…':'Nachricht schreiben…','Send':'Senden','Actions':'Aktionen','Local':'Lokal','Task':'Aufgabe','Your answer':'Ihre Antwort','Invalid model proposal':'Ungültiger Vorschlag','Planning stopped':'Planung angehalten','The plan did not pass validation.':'Der Plan hat die Prüfung nicht bestanden.'};
export const say=(c,ru,en)=>translated(en,language(c))??({ru,de:german[en],en})[language(c).split('-')[0]]??en;
export const waiting=c=>c?.messages?.find(m=>m.approval_run?.pending?.kind==='question'&&(!c.active||m.agent_run_id===c.active)&&(!m.state||m.state==='waiting_for_answer'));
export const questionText=text=>e(text).replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/`([^`\n]+)`/g,'<code>$1</code>');
export function readableQuestion(chat,text){
 const task=chat?.task;
 if(!task?.plan||typeof text!=='string')return text;
 const labels=new Map([...(task.plan.steps||[]).map(s=>[s.id,s.goal]),...(task.conditions||[]).map(p=>[p.id,p.label])]);
 // Only substitute generated references in prose. Quoted text and source
 // identifiers are owner data. Keep the original pending question intact.
 const columns=new Set((task.files||[]).flatMap(f=>f.header?.columns||[]));
 return text.replace(/`[^`]*`|«[^»]*»|"[^"]*"|(?<![\p{L}\p{N}_])(?:stage\d+|limit\d+|s[0-9a-f]{32}|digits_[0-9a-f]+|group_rule)(?![\p{L}\p{N}_])/gu,
  key=>labels.get(key)&&!columns.has(key)?'«'+labels.get(key)+'»':key);
}
export function questionCard(m,screen){
 const p=m.approval_run?.pending,c=screen?.current;
 if(p?.kind!=='question')return '';
 return `<section class="chat-question" data-render-key="chat-question-${e(p.id)}" aria-labelledby="ask-${e(p.id)}">
 <h3 id="ask-${e(p.id)}">${say(c,'Нужен ваш ответ','Your answer is needed')}</h3>
 <div class="question-text" id="chat-question-${e(p.id)}"${c?.dialogue?.response_language?` lang="${e(c.dialogue.response_language)}"`:''}>${questionText(readableQuestion(c,p.question))}</div>
 ${p.options?.length?`<div class="local-actions">${p.options.map((v,i)=>`<button type="button" class="button secondary" data-chat="question-option" data-id="${e(m.id)}" data-pending-id="${e(p.id)}" data-option="${i}" ${screen?.answering?'disabled':''}>${e(v)}</button>`).join('')}</div>`:''}
 </section>`;
}

export function answerForm(c,screen,m){
 const p=m.approval_run.pending,draft=screen.questionDrafts[p.id]||{},busy=screen.answering;
 const issue=screen.drafts.hasError('question-'+p.id)?say(c,'Не удалось сохранить черновик. Скопируйте ответ перед перезагрузкой.','Draft save failed. Copy your answer before reloading.'):draft.error;
 return `<form id="chat-send" class="local-form answer-form" data-render-key="reply-${e(p.id)}" data-answer="${e(p.id)}">
 <label for="chat-message">${say(c,'Ответить на вопрос','Answer the question')}</label>
 <textarea id="chat-message" rows="1" required data-chat-question="${e(p.id)}" aria-describedby="chat-question-${e(p.id)}" placeholder="${say(c,'Напишите ответ…','Write your answer…')}" ${busy?'readonly':''}>\n${e(draft.text||'')}</textarea>
 ${issue?`<p class="reply-error" role="alert">${e(issue)}</p>`:''}
 <div class="chat-composer-actions"><small>${say(c,'Ответ не даёт разрешений','An answer grants no permissions')}</small>
 ${c.active?stopControl(c,screen,{compact:true}):''}
 <button type="submit" class="button primary" ${busy?'disabled':''}>${busy?say(c,'Отправка…','Sending…'):say(c,'Отправить ответ','Send answer')}</button></div></form>`;
}

// Preserve a reader's explicit resize during streaming. A cleared draft returns
// to autosizing. Keep state on the specific editor, never on the conversation.
const editorSizes=new WeakMap();
export function measure(editor){
 if(!editor?.style||!editor.scrollHeight)return;
 const limit=Math.min(160,Math.max(44,Math.floor((globalThis.visualViewport?.height||globalThis.innerHeight||800)*.23)));
 const prev=editorSizes.get(editor);
 const height=editor.style.height;
 const manual=editor.value && (height && height!==prev?.assigned && /^\d+(?:\.\d+)?px$/.test(height)
    ? parseFloat(height) : prev?.manual);
 const scroll=editor.scrollTop;
 editor.style.height='auto';
 const target=Math.min(limit,manual||editor.scrollHeight+2);
 editor.style.height=target+'px';
 editorSizes.set(editor,{assigned:editor.style.height,manual});
 editor.style.overflowY=editor.scrollHeight>target?'auto':'hidden';
 editor.scrollTop=scroll;
}

export function observeEditor(screen,editor){
 measure(editor);
 if(!editor){releaseEditor(screen);return;}
 if(!globalThis.ResizeObserver||screen.observed===editor)return;
 releaseEditor(screen);
 screen.observed=editor;
 let follow=false;
 const pane=editor.closest?.('.chat-conversation')?.querySelector?.('.chat-transcript');
 const track=()=>{
  const q=pane?.querySelector?.('.chat-question');
  if(!q)return;
  const box=q.getBoundingClientRect(),bounds=pane.getBoundingClientRect();
  follow=box.top>=bounds.top-3&&box.top<bounds.bottom;
 };
 track();
 pane?.addEventListener('scroll',track,{passive:true});
 screen.clearQuestionListener=()=>pane?.removeEventListener('scroll',track);
 const resize=()=>{
  measure(editor);
  if(follow&&editor.dataset?.chatQuestion&&pane?.isConnected)reveal(pane);
 };
 screen.editorResize=resize;
 let width=editor.clientWidth;
 screen.editorObserver=new ResizeObserver(()=>{if(width!==editor.clientWidth){width=editor.clientWidth;resize();}});
 screen.editorObserver.observe(editor);
 globalThis.visualViewport?.addEventListener('resize',resize);
}
export function releaseEditor(screen){
 screen.editorObserver?.disconnect();
 screen.clearQuestionListener?.();
 if(screen.editorResize)globalThis.visualViewport?.removeEventListener('resize',screen.editorResize);
 screen.observed=null;
}

// The first action must fit inside the transcript itself. The composer
// and the return button can take space without changing window.innerHeight.
export function choiceAction(panel){
 if(panel?.dataset?.phase!=='choose')return;
 return [...panel.querySelectorAll('.solve-option button[data-chat="solve-use"],.solve-create button[data-chat="solve-create"],.solve-create button[data-chat="solve-helper"]')]
   .find(el=>!el.disabled&&el.getClientRects().length);
}
export function revealChoice(node,button){
 const frame=node.getBoundingClientRect(),rect=button.getBoundingClientRect();
 const viewport=globalThis.visualViewport;
 const top=Math.max(frame.top,viewport?.offsetTop||0)+8;
 let bottom=Math.min(frame.bottom,viewport?viewport.height+viewport.offsetTop:innerHeight);
 for(const selector of ['.chat-composer','[data-chat="jump"]']){
  const cover=document.querySelector(selector)?.getBoundingClientRect();
  if(cover?.height&&cover.top>top&&cover.left<rect.right&&cover.right>rect.left)bottom=Math.min(bottom,cover.top);
 }
 bottom-=10;
 const option=button.closest('.solve-option');
 const cue=option?.querySelector('.warning')||option?.querySelector('.option-title')||button;
 const start=cue.getBoundingClientRect().top;
 if(rect.bottom>bottom||rect.top<top||start<top&&rect.bottom-start<=bottom-top){
   node.scrollTop+=Math.max(rect.bottom-bottom,Math.min(start-top,0));
 }
}

export function reveal(node){
 const question=node?.querySelector?.('.chat-question')||node?.querySelector?.('[data-review-anchor]');
 if(question){
  const frame=node.getBoundingClientRect();
  const pick=choiceAction(question);
  if(pick){
   node.scrollTop+=question.getBoundingClientRect().top-frame.top-12;
   revealChoice(node,pick);
   return;
  }
  const first=question.querySelector?.('.decision-summary .term-line,.decision-output');
  const action=question.querySelector?.('[data-chat="solve-approve"]');
  let top=question.getBoundingClientRect().top-14;
  if(first?.getClientRects?.().length&&action?.getClientRects?.().length){
   const bottom=Math.min(frame.bottom,globalThis.visualViewport?.height||frame.bottom,
    globalThis.document?.getElementById?.('chat-message')?.getBoundingClientRect?.().top||frame.bottom);
   const buttons=action.closest?.('.decision-buttons')||action;
   const edge=buttons.getBoundingClientRect().bottom;
   const start=first.getBoundingClientRect().top-8;
   const end=edge+10-start<=bottom-frame.top?edge:action.getBoundingClientRect().bottom;
   top=Math.min(start,Math.max(top,end+10-(bottom-frame.top)));
  }
  node.scrollTop+=top-frame.top;
 }
 else if(node)node.scrollTop=node.scrollHeight;
}

export async function answer(screen,m,action,target){
 const c=screen.current,owner=screen.h.owner(),r=m?.approval_run,p=r?.pending;
 if(screen.answering||p?.kind!=='question'||p.id!==target.dataset.pendingId||waiting(c)!==m)return;
 const draft=screen.questionDrafts[p.id]??={text:''};
 const owns=()=>screen.h.owns(owner)&&screen.current?.id===c.id;
 if(action==='question-option'){
  const option=p.options?.[Number(target.dataset.option)];
  if(typeof option==='string'){
   draft.text=draft.text?draft.text+'\n'+option:option;
   screen.drafts.queue('question-'+p.id,draft.text,c.id);
   screen.h.render();
   const editor=globalThis.document?.getElementById?.('chat-message');
   if(editor){editor.value=draft.text;measure(editor);editor.focus({preventScroll:true});editor.setSelectionRange(editor.value.length,editor.value.length);}
  }
  return;
 }
 const text=draft.text;
 if(!text?.trim()||new TextEncoder().encode(text).length>8192){
  draft.error=say(c,'Введите ответ до 8192 байт.','Enter an answer up to 8192 bytes.');screen.h.render();return;
 }
 const path='/chats/'+c.id;
 screen.revealRequest={id:c.id,question:p.id,revision:c.task?.revision};
 screen.answering=true;draft.error='';screen.h.render();
 const reconcile=async()=>{
  const fresh=await screen.client.call(path);
  const current=waiting(fresh)?.approval_run;
  if(!owns())return false;
  screen.current=fresh;
  await screen.drafts.questions(fresh,owns);
  screen.schedule();
  return current?.pending.id===p.id&&current.pending.digest===p.digest&&current.revision===r.revision;
 };
 try{
  if(draft.delivery){
   if(!await reconcile())return;
   if(draft.delivery.text!==text)draft.delivery=null;
  }
  draft.delivery??={run_id:r.id,operation_id:operationKey(),expected_revision:r.revision,pending_id:p.id,pending_digest:p.digest,text};
  const result=await screen.client.call(path+'/answer',{method:'POST',body:draft.delivery});
  delete screen.questionDrafts[p.id];
  screen.drafts.queue('question-'+p.id,'',c.id);
  if(owns()){
   if(result?.id===c.id){screen.current=result;await screen.drafts.questions(result,owns);screen.schedule();}
   else await screen.enter('chat/'+c.id);
  }
 }catch(err){
  if(screen.client.isSessionLoss(err))return;
  draft.error=say(c,'Отправка не подтверждена. Текст сохранён. Повторите отправку.','Delivery is unconfirmed. Your answer is kept. Try sending again.');
  try{await reconcile();}catch(check){if(screen.client.isSessionLoss(check))return;}
 }finally{screen.answering=false;if(owns())screen.h.render();}
}
