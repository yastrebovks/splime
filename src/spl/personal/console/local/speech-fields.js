import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {t} from './studio-messages.js';
import {localModelOptions} from './model-selector.js';

/** Both editors write the same speech_settings shape. Opening never records. */
export function speechFields(prefs,profiles,{attribute='data-chat-speech',prefix='chat-speech',remote=false}={}){
 const selected=profiles.find(p=>p.id===prefs.tts_profile)||(prefs.tts_profile==='auto'?profiles.find(p=>p.tasks?.['tts.speak']):null),voices=selected?.tasks?.['tts.speak']?.voices||[];
 const select=(key,label,task)=>`<label for="${prefix}-${key}">${e(label)}</label><select id="${prefix}-${key}" ${attribute}="${key}"><option value="auto" ${prefs[key]==='auto'?'selected':''}>${e(t('chat.speechAuto'))}</option>${localModelOptions(profiles,{task,value:prefs[key]==='auto'?'':prefs[key]})}</select>`;
 return `<div class="local-field">${select('dictation_profile',t('chat.dictationModel'),'asr.transcribe')}</div><div class="local-field">${select('tts_profile',t('chat.readAloudModel'),'tts.speak')}</div><div class="local-field"><label for="${prefix}-voice">${interfaceText("Read aloud voice")}</label><select id="${prefix}-voice" ${attribute}="voice"><option value="">${e(t('chat.speechModelDefault'))}</option>${prefs.voice&&!voices.some(v=>v.id===prefs.voice)?`<option selected value="${e(prefs.voice)}">Saved voice · ${e(prefs.voice)}</option>`:''}${voices.map(v=>`<option value="${e(v.id)}" ${prefs.voice===v.id?'selected':''}>${e(v.title)}${v.locale?' · '+e(v.locale):''}</option>`).join('')}</select></div><div class="local-field"><label for="${prefix}-speed">${interfaceText("Read aloud speed")}</label><input id="${prefix}-speed" type="range" min="0.5" max="2" step="0.05" value="${e(prefs.speed??1)}" ${attribute}="speed"></div><label><input type="checkbox" ${attribute}="auto_send" ${prefs.auto_send?'checked':''}>${e(t('chat.autoSendDictation'))}</label><p>${interfaceText('Dictation is editable by default.')}${remote?' '+interfaceText('Automatic sending sends recognized text to the remote provider.'):''} ${interfaceText('Reconnecting never repeats a send. Save to apply changes.')}</p>`;
}
