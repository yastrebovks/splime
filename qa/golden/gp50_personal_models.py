#!/usr/bin/env python3
"""Persistent Models controls through the Personal API (browser assertions supplement)."""
from support import Personal, main
import json,os,subprocess,shutil
from pathlib import Path
from spl.personal.local_ai import estimate
from copy import deepcopy
from types import SimpleNamespace
import time

def check():
    with Personal() as app:
        prefs = app.request('/experience/preferences')
        assert prefs['model_sort'] == 'size_asc' and not prefs['hide_unfit']
        baseline=dict(prefs)
        app.request('/experience/preferences', {'model_sort':'size_desc', 'hide_unfit':True})
        app.stop(); app.start()
        prefs = app.request('/experience/preferences')
        assert prefs=={**baseline,'model_sort':'size_desc','hide_unfit':True}
        app.request('/experience/preferences',{'model_sort':'size_asc','hide_unfit':False})
        app.stop();app.start()
        assert app.request('/experience/preferences')==baseline
    fixture_models()

def validate_estimate_fixtures(soft,partial):
    # Exact resource facts, not a whitelist of acceptable labels.
    required=(7<<30)+(4096*4096)+(512<<20)+(512<<20)
    assert soft['terms']['resident_bytes']==soft['terms']['reserved_bytes']==required
    assert soft['capacity']['bytes']==(8<<30)-(2<<30)<required
    assert soft['terms']['physical_minimum_bytes'] is None and soft['terms']['unknown_memory_terms']==[]
    assert soft['status']=='Tight' and soft['capacity']['status']=='Estimate exceeds memory capacity; review or try with warning'
    assert soft['gpu']['ram_bytes']==required and soft['gpu']['vram_bytes']==0
    assert partial['capacity']['bytes']==soft['capacity']['bytes']
    assert partial['terms']['resident_bytes']==required and partial['terms']['physical_minimum_bytes'] is None
    assert partial['capacity']['status']=='Fits on this computer' and partial['availability']['status']=='Not enough free memory now'
    assert partial['status']=='Tight' and partial['gpu']['ram_bytes']==required and partial['gpu']['vram_bytes']==0
    assert partial['terms']['available_bytes']==1<<30


def fixture_estimates():
    from spl.personal.gpu import offload_plan
    profile=dict(bytes=7<<30,kv_bytes_per_token=4096,recurrent_bytes=0,quantization='Q4_K_M',layers=32)
    host={'memory':{'total_bytes':8<<30,'available_bytes':1<<30},'gpus':[]}
    soft=estimate(profile,host)
    gpu={'id':'fixture-gpu','available':True,'backend':'Vulkan','discrete':True,'unified_memory':False,'memory_bytes':4<<30,'available_memory_bytes':64<<20}
    host['gpus']=[gpu];partial=estimate(profile,host)
    total=offload_plan(profile,partial,{k:v for k,v in gpu.items() if k!='available_memory_bytes'},'auto',-1)
    assert total['layers']==15 and total['vram_bytes']==4_076_863_488 and total['ram_bytes']==4_529_848_320
    assert total['ram_bytes']+total['vram_bytes']==partial['terms']['resident_bytes']
    assert total['ram_bytes']<=partial['capacity']['bytes']
    validate_estimate_fixtures(soft,partial)
    return profile,soft,partial


def verified_capacity_fixture(estimated):
    from spl.personal.memory_admission import assessment
    # Explicit controlled verified-minimum fact, not inferred from file size or
    # the estimate. The same real assessment owner derives the physical limit.
    resources={'policy':{'limits':{'memory_cap_bytes':64<<30,'os_reserve_bytes':2<<30}},
        'inventory':{'hardware':{'physical_memory_bytes':8<<30},'sampled_at':time.time(),'max_age_seconds':5,
            'readings':{'available_memory':{'value':1<<30,'source':'controlled verified fixture','kind':'measured'}}}}
    memory=assessment(SimpleNamespace(),{'memory_bytes':estimated['terms']['resident_bytes'],
        'physical_minimum_bytes':7<<30,'physical_minimum_verified':True,'memory_terms':estimated['terms']},resources=resources)
    assert memory['classification']=='physical_minimum' and memory['known_lower_bound_bytes']==7<<30
    assert memory['hard_exceeded']==['physical memory after the OS reserve']
    assert memory['known_lower_bound_bytes']>memory['limits']['physical memory after the OS reserve']==6<<30
    hard=deepcopy(estimated);hard.update(status="Won't fit",estimate_placement='host',memory_class_bytes=8<<30,memory_assessment=memory)
    hard['capacity']={'status':"Won't fit on this computer",'bytes':min(memory['limits'].values())}
    hard['availability']={'status':memory['message'],'hint':'Review the verified physical minimum.'}
    return hard


def fixture_models():
    profile,soft,fits_total=fixture_estimates();hard=verified_capacity_fixture(soft)
    base=dict(profile,id='large',title='Large',state='not_downloaded',downloadable=True,fit=hard,languages=['English'],license='Apache-2.0')
    rows=[base,{**base,'id':'pressure','title':'Free memory pressure','fit':fits_total},{**base,'id':'soft','title':'Estimate needs review','fit':soft},{**base,'id':'import','title':'Imported','origin':'imported'},
          {**base,'id':'downloaded','title':'Downloaded','state':'ready'},{**base,'id':'legacy','title':'Legacy reference','legacy':True},
          {**base,'id':'reference','title':'Unavailable reference','downloadable':False}]
    module=(Path(__file__).resolve().parents[2]/'src/spl/personal/console/local/native-models.js').as_uri()
    code="""const {NativeModelScreen}=await import(MODULE);
const client={call:async(p,o)=>o.body,isSessionLoss:()=>false};
const screen=new NativeModelScreen(client,{owner:()=>({}),owns:()=>true,render:()=>{}});
screen.entries=ROWS;screen.preferences={model_sort:'size_asc',hide_unfit:true};
let html=screen.page();
for(const text of ['3 models hidden','Show all','Free memory pressure','Not enough free memory now','Estimate needs review','Estimate exceeds memory capacity; review or try with warning'])if(!html.includes(text))throw Error('Missing '+text);
for(const text of ['Legacy reference','Unavailable reference','>Large<','>Imported<','>Downloaded<'])if(html.includes(text))throw Error('Unexpected '+text);
await screen.action('show-all');html=screen.page();if(!html.includes('>Large<')||html.includes('3 models hidden'))throw Error('Show all failed');screen.retire();
""".replace('MODULE',json.dumps(module)).replace('ROWS',json.dumps(rows))
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    if not node or not shutil.which(node):
        print('SKIP: JavaScript model-list checks need Node (SPL_NODE or PATH).');return
    subprocess.run([node,'--input-type=module','-e',code],check=True,capture_output=True,text=True)

if __name__ == '__main__': main(50, check)
