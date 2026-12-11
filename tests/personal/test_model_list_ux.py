import subprocess
import os
import shutil
import pytest
from pathlib import Path


def test_import_has_one_explicit_size_labelled_consent_action():
    source = (Path(__file__).parents[2] / "src/spl/personal/console/local/model-import.js").resolve().as_uri()
    code = """const {ModelImportScreen}=await import(URL);
const screen=new ModelImportScreen({},{});
screen.review={notice:'Fixture review',total_bytes:2000000,files:[],metadata:null,fit:{capacity:{status:'Fits on this computer'}}};
const html=screen.page();
if(html.includes('data-import-field="consent"'))throw Error('Redundant consent checkbox');
if(!html.includes('Agree and import · 2 MB'))throw Error('Missing explicit consent and size');
""".replace("URL", repr(source))
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    if not node or not shutil.which(node):
        pytest.skip("Node is unavailable: set SPL_NODE or install node on PATH.")
    subprocess.run([node, "--input-type=module", "-e", code], check=True, capture_output=True, text=True)


def test_total_fit_filter_sort_import_and_download_exceptions():
    source = (Path(__file__).parents[2] / "src/spl/personal/console/local/model-list.js").resolve().as_uri()
    code = """const {modelList}=await import(URL);
const row=(id,bytes,extra={})=>({id,title:id,bytes,downloadable:true,fit:{capacity:{status:"Fits on this computer"},availability:{status:"Not enough free memory now"}},...extra});
const no={capacity:{status:"Won't fit on this computer"}};
const rows=[row('large',900,{fit:no}),row('pressure',200),row('import',800,{origin:'imported',fit:no}),row('downloaded',700,{state:'ready',fit:no}),row('legacy',1,{legacy:true}),row('reference',2,{downloadable:false})];
const a=modelList(rows,{hide_unfit:true});
if(a.hidden!==3||a.entries.map(x=>x.id).join()!=='pressure')throw Error(JSON.stringify(a));
const b=modelList(rows,{model_sort:'size_desc'});
if(b.entries.map(x=>x.id).join()!=='large,import,downloaded,pressure')throw Error(JSON.stringify(b));
""".replace("URL", repr(source))
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    if not node or not shutil.which(node):
        pytest.skip("Node is unavailable: set SPL_NODE or install node on PATH.")
    subprocess.run([node, "--input-type=module", "-e", code], check=True, capture_output=True, text=True)


def test_preference_mutation_wins_over_an_older_catalog_poll():
    source = (Path(__file__).parents[2] / "src/spl/personal/console/local/native-models.js").resolve().as_uri()
    code = """const {NativeModelScreen}=await import(URL);
let release;const old=new Promise(r=>release=r);
const client={call:async(path,options)=>path==='/experience/preferences'?(options?{model_sort:'size_desc',hide_unfit:false}:old):path==='/local-ai/catalog'?{profiles:[],digest:'x'}:{},isSessionLoss:()=>false};
const screen=new NativeModelScreen(client,{owner:()=>({}),owns:()=>true,render:()=>{}});
const read=screen.enter();await screen.preference({id:'model-sort',value:'size_desc'});release({model_sort:'size_asc',hide_unfit:false});await read;screen.retire();
if(screen.preferences.model_sort!=='size_desc')throw Error('Old poll overwrote the new preference');
""".replace("URL", repr(source))
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    if not node or not shutil.which(node):
        pytest.skip("Node is unavailable: set SPL_NODE or install node on PATH.")
    subprocess.run([node, "--input-type=module", "-e", code], check=True, capture_output=True, text=True)
