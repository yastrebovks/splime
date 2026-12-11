"""Exercise the real JS settings controller; no mirrored implementation."""

import os
from pathlib import Path
import shutil
import subprocess

import spl.personal


def test_presets_save_failure_and_queued_metrics():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node, "Provide the existing build-time Node parser with SPL_NODE."
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = r"""
      import assert from 'node:assert/strict';
      const {presetSettings,selectedPreset,settingsPanel}=await import(process.argv[1]+'/chat-settings.js');
      const {ChatScreen}=await import(process.argv[1]+'/chat.js');
      const {conversation}=await import(process.argv[1]+'/chat-layout.js');
      globalThis.document={visibilityState:'hidden',querySelector:()=>({focus:()=>{}})};
      const defaults={temperature:.7,top_p:.8,top_k:20,min_p:0,repeat_penalty:1,presence_penalty:1.5,frequency_penalty:0,seed:-1,stop:[],context_tokens:8192,max_tokens:2048,run_on:'auto',gpu_layers:-1};
      const current={...defaults,context_tokens:16384,max_tokens:4096,run_on:'cpu',gpu_layers:0,seed:42};
      for(const preset of ['precise','balanced','creative']){
        const next=presetSettings(current,defaults,preset);
        for(const key of ['context_tokens','max_tokens','run_on','gpu_layers','seed'])assert.equal(next[key],current[key]);
        assert.equal(selectedPreset(next,defaults),preset);
      }
      assert.equal(selectedPreset({...defaults,top_k:21},defaults),'custom');
      const info={settings:defaults,defaults,maximum_context:32768,plan:{requires_reload:true,blocked:false,notice:'Requires reloading'}};
      const calls=[];
      const screen=new ChatScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return path.endsWith('/preview')?info:{};}},
        {owner:()=>({}),owns:()=>true,route:()=> 'chat/one',render:()=>{}});
      screen.current={id:'one',model:'fixture',system_prompt:'',context:{notice:''},messages:[],backend:'local'};
      screen.settingsInfo=info;screen.settingsOpen=true;screen.settingsDraft=current;screen.enter=async()=>{};
      await screen.action('settings-save');
      assert.equal(calls.length,2);assert.equal(calls[1][1].body.confirm_reload,true);
      assert.equal(screen.settingsOpen,false);assert.equal(screen.settingsDraft,null);
      assert.match(screen.settingsNotice,/Settings saved/);
      screen.settingsOpen=true;screen.settingsDraft=current;
      screen.client.call=async(path)=>{if(path.endsWith('/preview'))return info;throw {publicMessage:'Controlled save refusal'};};
      await screen.action('settings-save');
      assert.equal(screen.settingsOpen,true);assert.equal(screen.settingsDraft,current);
      assert.equal(screen.settingsError,'Controlled save refusal');assert.equal(screen.error,'');
      const panel=settingsPanel(screen.current,info,current,null,null,{error:screen.settingsError,dirty:true});
      assert.match(panel,/role="alert"/);assert.match(panel,/Unsaved changes/);
      assert.equal((panel.match(/class="button primary"/g)||[]).length,1);assert.ok(!panel.includes('Apply ·'));
      screen.settingsOpen=false;screen.providers=[];screen.systemDraft=null;screen.settingsInfo=null;screen.settingsNotice='';screen.attachmentPanel=()=>'';
      screen.current.messages=[{id:'m',role:'assistant',state:'queued',content:'',backend:'CPU',model:'fixture',tokens_per_second:0}];
      assert.ok(!conversation(screen.current,screen).includes('tokens/s'));
      screen.current.messages[0].state='cancelled';screen.current.messages[0].end_confirmed=false;
      assert.ok(!conversation(screen.current,screen).includes('END confirmed'));
      screen.retire();
    """
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_studio_recorder_fallback_speaker_exports_and_partial_pages():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            r"""
      import assert from 'node:assert/strict';
      const {recorderType,subtitles,resultText,TaskWorkspace}=await import(process.argv[1]+'/task-workspace.js');
      for(const type of ['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4'])assert.equal(recorderType({isTypeSupported:t=>t===type}),type);
      assert.equal(recorderType({isTypeSupported:()=>false}),null);
      const result={speakers:[{id:'S1',label:'Alex'}],segments:[{start:1,end:3,speaker:'S1',text:'Approved.'}]};
      assert.match(subtitles(result),/Alex: Approved/);assert.match(resultText(result),/\[00:01\] Alex: Approved/);
      const workspace=new TaskWorkspace({},{});const html=workspace.result({id:'one',task:'ocr.document',state:'partial',phase:'Stopped',end_confirmed:true,completed_units:1,page_previews:[{index:1,media_ref:'one'},{index:2,media_ref:'two'}],result:{pages:[{index:1,text:'First page'}]}});
      assert.match(html,/Partial result/);assert.match(html,/Page 1 · Completed/);assert.match(html,/Page 2 · Not completed/);assert.match(html,/First page/);
    """,
            root,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def test_resources_route_renderer_contains_scoped_runtime_and_media_controls():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = r"""
      import assert from 'node:assert/strict';
      const {resourcesView}=await import(process.argv[1]+'/presentation.js');
      const model={profile_id:'qwen3.5-4b',state:'loaded',placement:'host',slots:[{busy:false}],reservation:{memory_bytes:4096},holders:[]};
      const state={resources:{policy:{limits:{memory_cap_bytes:8192}},model_pool:{models:[model]},media_storage:{objects:2,bytes:1024,retention_days:30}},resourceEditor:{values:{model_cpu_threads:1}}};
      const html=resourcesView(state,{});
      assert.match(html,/<h2>Model runtimes<\/h2>/);assert.match(html,/<h2>Media storage<\/h2>/);
      assert.match(html,/data-runtime-model-action="unload" data-profile="qwen3.5-4b"[^>]*>Unload/);
      assert.match(html,/aria-label="Force stop qwen3.5-4b"/);assert.match(html,/Review expired inputs/);
      model.slots[0].busy=true;model.holders=[{hard:true,message:'Used by Agent Approval run — generating',url:'#agent-run/one'}];
      const active=resourcesView(state,{});
      assert.match(active,/Used by Agent Approval run/);assert.match(active,/href="#agent-run\/one"/);
      assert.match(active,/data-runtime-model-action="unload"[^>]*disabled/);
      model.state='unknown';model.slots[0].busy=false;model.holders=[];
      const unknown=resourcesView(state,{});
      assert.match(unknown,/Status needs checking/);assert.match(unknown,/data-runtime-model-action="unload"[^>]*disabled/);
    """
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_studio_unknown_end_keeps_polling_and_fences_new_effects():
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    script = r"""
      import assert from 'node:assert/strict';
      const {TaskWorkspace}=await import(process.argv[1]+'/task-workspace.js');
      globalThis.document={visibilityState:'visible'};
      let scheduled=0,reads=0;globalThis.setTimeout=()=>{scheduled++;return scheduled;};globalThis.clearTimeout=()=>{};
      const w=new TaskWorkspace({call:async()=>{reads++;return {...w.current};}},{route:()=> 'studio/asr.transcribe',owner:()=> 'owner',owns:()=>true,render:()=>{}});
      w.definitions=[{id:'asr.transcribe',ready_profiles:['whisper-base']}];w.files=[{name:'clip.wav',size:100,type:'audio/wav'}];
      w.current={id:'one',task:'asr.transcribe',state:'unknown',end_confirmed:false,phase:'Status needs checking'};
      w.schedule();assert.equal(scheduled,1,'Unknown END must continue to be reconciled on the visible page');
      assert.match(w.executor('asr.transcribe'),/data-tm="run" disabled/);
      document.visibilityState='hidden';w.schedule();await w.poll();assert.equal(reads,0,'Hidden Studio must not poll');
      document.visibilityState='visible';w.current={...w.current,state:'cancelled',end_confirmed:true,phase:'Stopping · waiting for runtime END'};
      const html=w.executor('asr.transcribe');assert.match(html,/<strong>Cancelled<\/strong>/);assert.ok(!html.includes('<strong>Stopping'));
      assert.ok(!html.includes('data-tm="run" disabled'));w.retire();
    """
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
