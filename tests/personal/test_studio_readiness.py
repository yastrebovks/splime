from .test_chat_ui2 import js


def test_visible_readiness_refuses_revoked_selection_without_losing_file():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'visible'};const owner={};
const s=new TaskWorkspace({call:async()=>[{id:'asr.transcribe',ready_profiles:['other'],profile_titles:{revoked:'Previously selected model'},languages:{revoked:['ru']}}]},{owner:()=>owner,owns:()=>true,route:()=> 'studio/asr.transcribe',render:()=>{}});
s.files=[{name:'kept.wav',type:'audio/wav',size:10}];s.profile='revoked';s.options.language='auto';
await s.refreshReadiness();if(s.files[0].name!=='kept.wav'||!s.runDisabled('asr.transcribe'))throw Error('Revocation lost input or permitted a stale profile');
const html=s.executor('asr.transcribe');if(!html.includes('Previously selected model · Needs setup')||!html.includes('Your input is kept.'))throw Error('The rendered selection silently switched to Auto');
s.retire();let calls=0;s.client.call=async()=>{calls++;};document.visibilityState='hidden';await s.refreshReadiness();if(calls)throw Error('Hidden Studio polled readiness');''')
