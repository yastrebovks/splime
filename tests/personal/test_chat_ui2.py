import os
import shutil
import subprocess
from pathlib import Path
import pytest

ROOT = Path(__file__).parents[2]


def js(code):
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    if not node or not shutil.which(node):
        pytest.skip("Node unavailable: use SPL_NODE or put node on PATH.")
    subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            code.replace("ROOT_URI", repr((ROOT / "src/spl/personal/console/local").resolve().as_uri())),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def test_enter_shortcuts_and_composition_are_explicit():
    js("""const {shouldSend}=await import(ROOT_URI+'/chat-settings.js');
for(const ev of [{key:'Enter'},{key:'Enter',ctrlKey:true},{key:'Enter',metaKey:true}])if(!shouldSend(ev))throw Error('Send shortcut missing');
for(const ev of [{key:'Enter',shiftKey:true},{key:'Enter',isComposing:true},{key:'Enter',keyCode:229},{key:'a'}])if(shouldSend(ev))throw Error('Unexpected send');""")


def test_provider_removal_requires_in_page_confirmation_and_one_delete():
    js("""const {ExperienceScreen}=await import(ROOT_URI+'/experience.js');
let calls=[];globalThis.confirm=()=>{throw Error('Native confirm forbidden')};
const screen=new ExperienceScreen({call:async(path,options)=>{calls.push([path,options]);return []}},{render:()=>{}});
screen.providers=[{id:'p1',name:'First',base_url:'https://example.org/v1'}];
await screen.providerAction('delete','p1');
if(calls.length||!screen.remoteForm().includes('data-chat-provider="confirm-delete"'))throw Error('Missing in-page confirmation');
await screen.providerAction('confirm-delete','p1');
if(calls.filter(([p,o])=>p==='/chat-providers/p1'&&o.method==='DELETE').length!==1)throw Error('Missing exact DELETE');""")


def test_provider_test_result_stays_with_its_provider():
    js("""const {ExperienceScreen}=await import(ROOT_URI+'/experience.js');
const rows=[{id:'p1',name:'First provider',base_url:'https://first.example/v1'},{id:'p2',name:'Second provider',base_url:'https://second.example/v1'}];
const screen=new ExperienceScreen({call:async(path)=>path.endsWith('/test')?{models:['one']}:rows},{render:()=>{}});
screen.providers=rows;await screen.providerAction('test','p2');const html=screen.remoteForm();
if(html.indexOf('Connection works')<html.indexOf('Second provider'))throw Error('Result detached from provider');""")
