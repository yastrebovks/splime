"""Exercise Studio's actual controller across routes and readiness changes."""
import os
from pathlib import Path
import shutil
import subprocess
import spl.personal


def test_inputs_are_task_scoped_validated_and_preserved_during_readiness_refresh():
    node=os.environ.get('SPL_NODE') or shutil.which('node');assert node
    root=(Path(spl.personal.__file__).parent/'console/local').as_uri()
    script=r'''
      import assert from 'node:assert/strict';
      const {TaskWorkspace}=await import(process.argv[1]+'/task-workspace.js');
      globalThis.document={visibilityState:'visible',getElementById:()=>null,querySelector:()=>null};
      globalThis.location={hash:'#studio/vision.describe'};globalThis.history={replaceState:()=>{}};
      let route='studio/vision.describe',calls=[],scheduled=[];
      globalThis.setTimeout=(fn,ms)=>{scheduled.push([fn,ms]);return scheduled.length;};globalThis.clearTimeout=()=>{};
      const definitions=['vision.describe','asr.transcribe','ocr.document'].map(id=>({id,ready_profiles:['fixture']}));
      const w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path)=>{calls.push(path);return path==='/local-ai/tasks'?definitions:[];}},
        {owner:()=> 'owner',owns:()=>true,route:()=>route,render:()=>{}});
      await w.enter();
      const image=new File(['png'],'image.png',{type:'image/png'}),audio=new File(['wav'],'recording.wav',{type:'audio/wav'});
      await w.change({id:'studio-files',dataset:{},files:[image]});w.options.prompt='Read the graph';w.profile='fixture';
      w.retire();route='studio/asr.transcribe';location.hash='#'+route;await w.enter();
      assert.equal(w.files.length,0);assert.equal(w.profile,'auto');
      await w.change({id:'studio-files',dataset:{},files:[image]});assert.match(w.inputError(),/audio or video/);assert.equal(w.runDisabled('asr.transcribe'),true);
      calls=[];await w.run('owner');assert.equal(calls.length,0,'Invalid files must not upload or dispatch');
      await w.change({id:'studio-files',dataset:{},files:[audio]});assert.equal(w.inputError(),'');
      w.options.language='en';calls=[];await w.refreshReadiness();
      assert.deepEqual(calls,['/local-ai/tasks','/local-ai/catalog?scope=my&limit=100&offset=0']);assert.equal(w.files[0],audio);assert.equal(w.options.language,'en');
      assert.equal(scheduled.at(-1)[1],5000);
      document.visibilityState='hidden';calls=[];w.schedule();await w.refreshReadiness();assert.equal(calls.length,0);
      document.visibilityState='visible';w.retire();route='studio/vision.describe';location.hash='#'+route;await w.enter();
      assert.equal(w.files[0],image);assert.equal(w.options.prompt,'Read the graph');assert.equal(w.profile,'fixture');
      w.retire();route='studio/ocr.document';location.hash='#'+route;await w.enter();
      await w.change({id:'studio-files',dataset:{},files:[audio]});assert.match(w.inputError(),/PDF or image/);
      await w.change({id:'studio-files',dataset:{},files:[image]});
      for(const value of ['3-1','0','1-2','1,,2','1-1001']){w.options.pages=value;assert.match(w.inputError(),/Pages:/);assert.equal(w.runDisabled('ocr.document'),true);}
      w.options.pages='1';assert.equal(w.inputError(),'');assert.equal(w.runDisabled('ocr.document'),false);
      assert.match(w.executor('ocr.document'),/aria-label="Remove image.png"/);
      w.current={id:'active',task:'ocr.document',state:'unknown',end_confirmed:false};
      await w.action('remove-input','0');assert.equal(w.files.length,1,'Unknown END must fence input mutations');
      w.current={...w.current,end_confirmed:true};await w.action('remove-input','0');assert.equal(w.files.length,0);
      w.reset();assert.equal(w.drafts.size,0,'Session retirement must clear all drafts');
      w.catalog={profiles:[],facet_counts:{}};w.preferences={};
      assert.match(w.models(),/data-tm="import"/);assert.ok(!w.models().includes('mode=advanced">Import'));
      await w.action('import');assert.equal(w.imports.open,true);assert.equal(w.imports.draft.kind,'bundle');
      await w.imports.action('close');await w.action('import-local');assert.equal(w.imports.open,true);assert.equal(w.imports.draft.kind,'local');
      const imported=w.models();assert.match(imported,/Choose model file/);assert.match(imported,/Hugging Face/);assert.equal(w.imports.draft.placement,'docker');
      w.imports.review={files:[],total_bytes:32,license:'MIT',notice:'Fixture preview',risk_tier:'B'};
      assert.match(w.models(),/In Docker · Recommended/);
      await w.imports.action('close');assert.equal(w.imports.open,false);assert.match(w.models(),/data-tm="import"/);
      w.reset();
    '''
    result=subprocess.run([node,'--input-type=module','--eval',script,root],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
