from .test_chat_ui2 import js


def test_new_executors_are_real_routes_including_saved_results():
    js('''const {routeInfo13}=await import(ROOT_URI+'/console13.js');
for(const task of ['tts.speak','image.remove_background','image.generate','image.edit','image.upscale']){const value=routeInfo13('#studio/'+task+'?run=01a2436d-3750-7369-966d-5c5d5093ea13');if(value.route!=='studio/'+task)throw Error('Published executor route is unavailable: '+task);}''')


def test_read_aloud_has_text_voice_speed_and_keeps_text_when_playing_a_sample():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/tts.speak'};globalThis.history={replaceState:()=>{}};
const owner={};let requests=[];
const s=new TaskWorkspace({call:async(path,options)=>{requests.push([path,options.body]);return {id:'sample',task:'tts.speak',end_confirmed:false};}},{owner:()=>owner,owns:()=>true,route:()=> 'studio/tts.speak',render:()=>{}});
s.definitions=[{id:'tts.speak',ready_profiles:['ru'],profile_titles:{ru:'Russian model'},profile_options:{ru:{default_voice:'female_0',voices:[{id:'female_0',speaker_id:0,locale:'ru-RU',title:'Russian voice'}]}}}];s.profile='ru';s.options.text='Editable owner text <img src=x>';s.options.speed=1.25;
if(s.runDisabled('tts.speak'))throw Error('Read aloud incorrectly requires a media file');
const html=s.executor('tts.speak');if(!html.includes('Russian voice')||!html.includes('Speech speed')||html.includes('<img src=x>'))throw Error('Missing or unsafe speech controls');
await s.run(owner,{sample:true});if(requests.length!==1||requests[0][1].input.text===s.options.text||!requests[0][1].input.text.startsWith('Привет')||requests[0][1].options.speed!==1.25)throw Error('Sample altered the draft or used the wrong voice language');
if(s.options.text!=='Editable owner text <img src=x>')throw Error('Sample discarded editable input');s.retire();''')


def test_image_mask_becomes_a_file_without_a_csp_blocked_fetch():
    js('''const {maskFile,imageControls,imageResult}=await import(ROOT_URI+'/task-images.js');
globalThis.fetch=()=>{throw Error('Mask conversion must not request a data URL');};
const file=maskFile('data:image/png;base64,iVBORw0KGgo=');
if(file.name!=='edit-mask.png'||file.type!=='image/png'||file.size!==8)throw Error('Mask bytes changed');
const controls=imageControls('image.edit',{prompt:'<img src=x>',strength:1,useMask:false},null);
if(controls.includes('<img src=x>')||!controls.includes('&lt;img'))throw Error('Unsafe edit instruction');
const result=imageResult({id:'run',task:'image.generate',source:'Studio',input_scope:['owner','owner-fixture'],options:{steps:4},result:{images:[{media:'media:'+'a'.repeat(64),width:256,height:256,seed:42}]},end_confirmed:true});
for(const text of ['Download PNG','Copy image','Use as input','Reuse settings','Remove background','Upscale'])if(!result.includes(text))throw Error('Missing image action '+text);''')



def test_non_distilled_image_controls_follow_the_selected_profile():
    js('''const {imageControls}=await import(ROOT_URI+'/task-images.js');
const html=imageControls('image.generate',{prompt:'test',negative_prompt:'<img src=x>',guidance:2.5},null,{guidance_range:[1,10],negative_prompt:true,max_steps:50});
if(!html.includes('Negative prompt')||!html.includes('Guidance (model default when empty)')||!html.includes('max="50"')||html.includes('<img src=x>'))throw Error('Missing selected-family bounds or unsafe prompt');''')


def test_switching_image_profile_keeps_incompatible_options_editable():
    js('''const {imageControls}=await import(ROOT_URI+'/task-images.js');const html=imageControls('image.generate',{prompt:'image',negative_prompt:'old restriction',guidance:2.5},null,{});
if(!html.includes('Negative prompt')||!html.includes('old restriction')||!html.includes('Guidance (model default when empty)'))throw Error('Hidden invalid field cannot be cleared');''')


def test_image_actions_never_infer_owner_scope_from_missing_or_function_metadata():
    js('''const {imageResult}=await import(ROOT_URI+'/task-images.js');
const base={id:'run',task:'image.generate',options:{steps:4},result:{images:[{media:'media:'+'a'.repeat(64),width:256,height:256,seed:42}]},end_confirmed:true};
for(const row of [base,{...base,source:'Function',input_scope:['function','private-task']}]){
const html=imageResult(row);if(html.includes('data-tm="image-next"')||html.includes('data-tm="continue"'))throw Error('Missing or Function scope gained owner media continuation');
if(!html.includes('Download PNG')||!html.includes('Copy image'))throw Error('Allowed result access disappeared');
}
const scoped=imageResult({...base,source:'Function',input_scope:['function','private-task']});if(!scoped.includes('data-tm="accept-settings"'))throw Error('Explicit visible-settings reuse disappeared');''')
