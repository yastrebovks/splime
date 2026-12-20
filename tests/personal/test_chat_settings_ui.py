from .test_chat_ui2 import js


def test_invalid_settings_stay_local_until_corrected_and_saved():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
globalThis.document={visibilityState:'hidden',querySelector:()=>null};
const calls=[],settings={temperature:.7,context_tokens:8192,max_tokens:512,stop:[]};
const screen=new ChatScreen({session:{installation_id:'test',project_id:'test'},isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return {plan:{}};}},{owner:()=>1,owns:()=>true,route:()=> 'chat/a',render:()=>{}});
screen.current={id:'a',backend:'local',settings,system_prompt:'Saved instruction',messages:[]};
screen.settingsInfo={settings,defaults:settings,maximum_context:32768};screen.settingsOpen=true;
screen.settingsDraft={...settings,temperature:3};screen.systemDraft='Unsent instruction';
await screen.previewSettings();
if(calls.length||!screen.settingsError.includes('Temperature')||screen.settingsDraft.temperature!==3)throw Error('Invalid preview contacted the server or lost its input');
for(const action of ['settings-save','settings-default','settings-confirm']){
 await screen.action(action,null,{});
 if(calls.length||!screen.settingsOpen||screen.settingsSaving||screen.settingsDraft.temperature!==3||screen.systemDraft!=='Unsent instruction'||screen.current.settings.temperature!==.7)throw Error('Invalid save made a request or changed the draft/saved settings');
}
let entered=0;screen.enter=async route=>{if(route!=='chat/a')throw Error('Wrong chat');entered++;};
screen.draftInput({dataset:{chatSetting:'temperature'},value:'.3'});
await screen.previewSettings();
if(calls.length!==1||calls[0][1].body.temperature!==.3||screen.settingsError)throw Error('Corrected preview failed');
await screen.action('settings-save',null,{});
if(calls.length!==3||calls[1][0]!=='/chats/a/settings/preview'||calls[2][1].method!=='PATCH'||calls[2][1].body.settings.temperature!==.3||calls[2][1].body.system_prompt!=='Unsent instruction'||screen.settingsOpen||entered!==1)throw Error('Corrected settings did not follow the ordinary save path exactly once');
screen.retire();''')


def test_invalid_draft_cannot_be_overwritten_by_an_older_valid_preview():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
globalThis.document={visibilityState:'hidden'};let resolve;const calls=[];
const settings={temperature:.7,context_tokens:8192,max_tokens:512,stop:[]};
const screen=new ChatScreen({call:async(path,options)=>{calls.push([path,options]);return calls.length===1?await new Promise(done=>resolve=done):{plan:{}};}},{owner:()=>1,owns:()=>true,render:()=>{}});
screen.current={id:'a',backend:'local'};screen.settingsInfo={settings,maximum_context:32768};screen.settingsOpen=true;
const pending=screen.previewSettings();await Promise.resolve();
screen.draftInput({dataset:{chatSetting:'temperature'},value:'3'});
resolve({plan:{},obsolete:true});await pending;
if(screen.settingsReview?.obsolete||screen.settingsDraft.temperature!==3)throw Error('Old valid preview replaced the changed draft before its debounce');
await screen.previewSettings();
if(calls.length!==1||!screen.settingsError||screen.settingsReview?.obsolete||screen.settingsDraft.temperature!==3)throw Error('Invalid draft made another request or lost its error');
screen.retire();''')
