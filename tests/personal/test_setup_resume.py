from .test_chat_ui2 import js


def test_setup_opens_while_reading_and_shows_failure_with_retry():
    js("""const {ExperienceScreen}=await import(ROOT_URI+'/experience.js');
globalThis.document={activeElement:null,getElementById:()=>null,querySelector:()=>null};let reject;
const screen=new ExperienceScreen({session:{},call:()=>new Promise((_,r)=>reject=r)},{render:()=>{},python:{}});
const opened=screen.action('open');
if(!screen.wizard().includes('Reading saved setup'))throw Error('Button has no immediate result');
reject({publicMessage:'Temporary storage failure'});await opened;
if(!screen.wizard().includes('Temporary storage failure')||!screen.wizard().includes('Try again'))throw Error('Failed read silently hid setup');
await screen.action('close');if(screen.wizard())throw Error('Failed wizard could not close');""")


def test_setup_resumes_saved_step_even_if_optional_recommendations_fail():
    js("""const {ExperienceScreen}=await import(ROOT_URI+'/experience.js');
globalThis.document={activeElement:null,getElementById:()=>null,querySelector:()=>null};
const state={step:5,skipped:[2],completed:false};const calls=[];
const client={session:{},call:async(p,o)=>{calls.push([p,o]);if(p==='/experience/starter-status')throw Error('No recommendations');return o?{...state,step:6}:state;}};
const screen=new ExperienceScreen(client,{render:()=>{},python:{enter:async()=>{},environment:{state:'ready'},gpuModels:[]}});
await screen.action('open');if(!screen.wizard().includes('Server connection (optional)')||!screen.wizard().includes('Starter suggestions could not be read.')||!screen.wizard().includes('Retry setup information')||screen.state.step!==5||calls.some(([,o])=>o)||calls.filter(([p])=>p==='/experience/starter-status').length!==1)throw Error('Saved step lost because optional suggestions failed');
await screen.action('skip');if(calls.at(-1)[1].body.step!==5||!screen.wizard().includes('Finish setup'))throw Error('Saved server step cannot be skipped');
await screen.action('finish');if(screen.open)throw Error('Completed setup remains open');""")
