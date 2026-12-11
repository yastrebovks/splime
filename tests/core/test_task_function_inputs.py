"""Official task forms use files and readable results without altering schemas."""

import os
from pathlib import Path
import shutil
import subprocess
import spl.personal


def test_official_function_media_form_and_readable_meeting_notes():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = r"""
      import assert from 'node:assert/strict';
      const {functionInputSchema,inputFields}=await import(process.argv[1]+'/inputs.js');
      const {readableResult,speakerTimeline}=await import(process.argv[1]+'/task-result.js');
      const {PythonScreen}=await import(process.argv[1]+'/python.js');
      const saved={id:'notes',generated_by:{name:'splime-official',recipe_id:'meeting-notes'},input_schema:{type:'object',properties:{audio:{type:'string',default:''},transcript:{anyOf:[{type:'object'},{type:'null'}],default:null}}}};
      const original=JSON.stringify(saved.input_schema),schema=functionInputSchema(saved),html=inputFields(schema);
      assert.match(html,/data-function-media="audio"/);assert.match(html,/accept="audio\/\*,video\/\*"/);
      assert.match(html,/<details><summary>Advanced · use a saved transcript/);
      assert.equal(JSON.stringify(saved.input_schema),original,'Presentation must not mutate an approved schema');
      assert.equal(functionInputSchema({...saved,generated_by:null}).properties.audio.format,undefined);
      const output=readableResult({notes:{summary:'<unsafe>',decisions:['Approved'],actions:['Send draft']},speakers:[{id:'S1',label:'Alex'}],transcript:{segments:[{speaker:'S1',text:'Meeting fixture'}]}});
      assert.match(output,/Summary/);assert.match(output,/Decisions/);assert.match(output,/<h3>Action items<\/h3>/);assert.match(output,/Alex/);assert.ok(!output.includes('<unsafe>'));
      assert.ok(output.indexOf('Advanced · JSON result')>output.indexOf('Send draft'));
      const timeline=speakerTimeline({duration_s:12,speakers:[{id:'S1',label:'Alex <safe>'}],turns:[{speaker:'S1',start:1,end:3}]});
      assert.match(timeline,/aria-label="Speaker timeline"/);assert.match(timeline,/data-tm="seek" data-id="1"/);assert.match(timeline,/00:01–00:03/);assert.match(timeline,/Alex &lt;safe&gt;/);
      const long=speakerTimeline({duration_s:500,speakers:[],turns:Array.from({length:250},(_,i)=>({speaker:'S1',start:i,end:i+1}))},1);
      assert.match(long,/Turns 101–200 of 250/);assert.equal((long.match(/data-tm="seek"/g)||[]).length,100);
      let dispatched=0;
      const screen=new PythonScreen({call:async()=>{dispatched++;},isSessionLoss:()=>false},{owner:()=> 'owner',owns:()=>true,render:()=>{},route:()=> 'overview'});
      screen.solutions=[saved];screen.select(saved.id);
      await screen.attachFunction('audio',[new File(['pdf'],'document.pdf',{type:'application/pdf'})]);
      assert.equal(dispatched,0);assert.match(screen.buffer().errors.audio,/indicated type/);
      const ready=inputFields(schema,{audio:'media:'+'a'.repeat(64)}, {}, 'input', {}, [],{audio:[{filename:'meeting.wav'}]});
      assert.match(ready,/meeting.wav/);assert.match(ready,/data-function-media-remove="audio"/);
      screen.tasks=[{id:'cancelled-notes',name:'Meeting notes',state:'cancelled',source:'Personal',created_at:0,
        model_usage:{calls:2,tokens:0},model_calls:[
          {profile_id:'whisper',task:'asr.transcribe',state:'succeeded',request_end_confirmed:true,task_model_id:'saved-asr'},
          {profile_id:'diarizer',task:'audio.diarize',state:'failed',request_end_confirmed:true,task_model_id:null}],arguments:{}}];
      const stopped=screen.page('task/cancelled-notes');
      assert.match(stopped,/href="#studio\/asr.transcribe\?run=saved-asr"/);
      assert.equal((stopped.match(/Open stage result/g)||[]).length,1,'An undispatched stage has no saved result');
      assert.ok(!stopped.includes('<h3>Result</h3>'),'A completed child is not final meeting notes');
      screen.retire();
    """
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_function_handoff_is_persisted_before_navigation():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = """const {PythonScreen}=await import(process.argv[1]+'/python.js');
let saved={revision:0,text:''};const client={session:{installation_id:'home'},isSessionLoss:()=>false,call:async(path,o)=>{if(o?.method==='PUT'){if(o.body.expected_revision!==saved.revision)throw Error('revision');saved={revision:saved.revision+1,text:o.body.text};}return saved;}};
const h={owner:()=> 'owner',owns:()=>true,render:()=>{}};
const first=new PythonScreen(client,h);first.solutions=[{id:'notes',input_schema:{properties:{transcript:{type:'object'}},required:[]}}];
const transcript={segments:[{start:0,end:1,text:'Mira sends the draft by Friday.'}]};
await first.stageFunctionInputs('notes',{transcript,notes_language:'en'});
const refreshed=new PythonScreen(client,h);await refreshed.restoreRunDraft();
if(refreshed.buffer().selected!=='notes'||JSON.stringify(refreshed.buffer().values.transcript)!==JSON.stringify(transcript))throw Error('Handoff lost on refresh');"""
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_nullable_string_paste_and_edit_preserve_crlf():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = """const {PythonScreen}=await import(process.argv[1]+'/python.js');
const screen=new PythonScreen({session:{installation_id:'home'}},{owner:()=> 'owner',owns:()=>true,render:()=>{},route:()=> 'overview'});
screen.solutions=[{id:'text',input_schema:{properties:{body:{anyOf:[{type:'string'},{type:'null'}],default:null}}}}];screen.select('text');
const target={tagName:'TEXTAREA',dataset:{argument:'body'},selectionStart:0,selectionEnd:0,value:'',setRangeText(text){this.value=text.replaceAll('\\r\\n','\\n');}};
let prevented=false;const text='a,b\\r\\n1,2\\r\\n';if(!screen.pasteString({target,clipboardData:{getData:()=>text},preventDefault(){prevented=true;}})||!prevented||screen.buffer().values.body!==text)throw Error('Nullable paste changed');
target.value='a,b\\n1,3\\n';screen.input(target);clearTimeout(screen.runDraftTimer);
if(screen.buffer().values.body!=='a,b\\r\\n1,3\\r\\n')throw Error('Nullable edit changed original line endings');"""
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
