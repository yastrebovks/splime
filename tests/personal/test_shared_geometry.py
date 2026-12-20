"""Shared controls retain browser-owned values and readable exact labels."""
from .browser_test_support import chrome_options
from .test_chat_ui2 import js


def test_long_native_choices_are_readable_without_changing_the_selection():
    js('''const {syncControlGeometry}=await import(ROOT_URI+'/geometry.js');
const node=()=>({className:'',textContent:'',hidden:false,setAttribute(){},classList:{contains:()=>true}});
globalThis.document={createElement:node};
const select=text=>({value:'exact-revision',selectedOptions:[{textContent:text}],parentElement:{},nextElementSibling:null,after(n){this.nextElementSibling=n;}});
const a=select('Long model and exact revision '.repeat(5)),b=select('Different model and exact revision '.repeat(5));
const root={querySelectorAll:q=>q.startsWith('select')?[a,b]:[]};
syncControlGeometry(root);const first=a.nextElementSibling;
if(a.value!=='exact-revision'||a.nextElementSibling===b.nextElementSibling||first.textContent!==a.selectedOptions[0].textContent)throw Error('Changed selection or mixed unnamed controls');
a.selectedOptions=[{textContent:'Short'}];syncControlGeometry(root);
if(a.nextElementSibling!==first||!first.hidden||first.textContent!=='Short'||b.nextElementSibling.hidden)throw Error('Stale selected label or replacement');''')


def test_table_regions_are_keyboard_reachable_and_keep_explicit_accessible_names():
    js('''const {syncControlGeometry}=await import(ROOT_URI+'/geometry.js');
const region=attrs=>({attrs,hasAttribute(k){return k in this.attrs;},setAttribute(k,v){this.attrs[k]=v;},querySelector(){return {getAttribute:()=> 'Functions',querySelector:()=>null};}});
const generic=region({}),named=region({'aria-label':'Saved task history',tabindex:'0',role:'region'});
syncControlGeometry({querySelectorAll:q=>q.startsWith('select')?[]:[generic,named]});
if(generic.attrs.tabindex!=='0'||generic.attrs.role!=='region'||generic.attrs['aria-label']!=='Functions'||named.attrs['aria-label']!=='Saved task history')throw Error('Unreachable scroll region or lost name');''')


def test_file_name_disclosure_preserves_file_input_and_handles_cancel_and_literal_text():
    js('''const {syncFilePickers}=await import(ROOT_URI+'/file-picker.js');
globalThis.document={createElement:()=>({setAttribute(){},textContent:'',hidden:false})};
const picker={name:null,querySelector(){return this.name;},append(n){this.name=n;}};
const files=[{name:'<b>long private file name</b>.gguf'}],input={files,closest:()=>picker};
syncFilePickers({querySelectorAll:()=>[input]});
if(input.files!==files||picker.name.textContent!==files[0].name||input.title!==files[0].name||picker.name.hidden)throw Error('File selection changed or name lost');
const name=picker.name;input.files=[];syncFilePickers({querySelectorAll:()=>[input]});
if(picker.name!==name||!name.hidden||name.textContent||input.title)throw Error('Cancelled selection retained stale name');''')


def test_closed_code_details_support_keyboard_scroll_and_survive_shell_patch(tmp_path):
    import functools
    import sys
    import time
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from threading import Thread
    from playwright.sync_api import sync_playwright, expect
    import spl.personal
    from spl.personal.control import CONTENT_SECURITY_POLICY

    module = r'''
import {syncControlGeometry} from '/console/local/geometry.js';
import {escapeText} from '/console/local/client.js';
import {patchContent} from '/console/ui/patchContent.js';
import {captureRenderContinuity,restoreRenderContinuity} from '/console/ui/renderContinuity.js';
const root=document.getElementById('keyboard-fixture');
const text=Array.from({length:180},(_,i)=>'Exact saved schema line '+i+': <literal value>').join('\n');
function render(){
 const continuity=captureRenderContinuity(document,window);
 patchContent(root,`<details id="code-details"><summary>Saved schema and diagnostics</summary><pre id="long-schema">${escapeText(text)}</pre></details><pre id="explicit-code" tabindex="-1">Explicit owner focus policy</pre><pre id="already-code" tabindex="0">Existing keyboard code region</pre>`);
 syncControlGeometry(root);restoreRenderContinuity(document,window,continuity);
}
window.keyboardFixture={render,text};render();document.documentElement.dataset.ready='1';
'''
    html = b'''<!doctype html><html lang="en"><meta charset="utf-8"><title>Keyboard code fixture</title><link rel="stylesheet" href="/console/styles.css"><link rel="stylesheet" href="/console/local/local.css"><link rel="stylesheet" href="/console/local/density.css"><body class="personal-density"><section class="personal-page-body"><a id="integration-action" class="button secondary" href="#integrations">Functions and Agents / MCP / Model API</a><form class="local-form"><label>Name<input id="provider-name"></label><label>Source<select id="model-source"><option>Local model file</option></select></label><label>Template<textarea id="model-template"></textarea></label><button id="save-provider" class="button primary">Save provider</button></form></section><main id="keyboard-fixture" class="local-stack"></main><script type="module" src="/keyboard-fixture.js"></script></body></html>'''
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            if self.path == '/': raw,kind=html,'text/html'
            elif self.path == '/keyboard-fixture.js': raw,kind=module.encode(),'text/javascript'
            elif self.path == '/favicon.ico': self.send_response(204);self.end_headers();return
            else: return super().do_GET()
            self.send_response(200)
            self.send_header('Content-Security-Policy',CONTENT_SECURITY_POLICY)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers(); self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(Path(spl.personal.__file__).parent)))
    worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,**chrome_options())
            try:
                for width in (1440,375):
                    page=browser.new_page(viewport={'width':width,'height':1000});errors=[]
                    page.on('pageerror',lambda error:errors.append(str(error)))
                    page.on('console',lambda message:errors.append(message.text) if message.type=='error' else None)
                    page.add_init_script("window.cspErrors=[];addEventListener('securitypolicyviolation',e=>cspErrors.push(e.effectiveDirective))")
                    response=page.goto('http://127.0.0.1:'+str(server.server_port));assert response.headers['content-security-policy']==CONTENT_SECURITY_POLICY
                    expect(page.locator('html')).to_have_attribute('data-ready','1')
                    # Grid actions stay intrinsic; bounded fields still fit a narrow screen.
                    for selector in ('#integration-action','#save-provider'):
                        assert page.locator(selector).evaluate('n=>n.getBoundingClientRect().width') < min(width,400)
                    for selector,maximum in (('#provider-name',800),('#model-source',650)):
                        assert page.locator(selector).evaluate('n=>n.getBoundingClientRect().width') <= min(width,maximum)
                    assert page.locator('#model-template').evaluate('n=>n.getBoundingClientRect().width') > width*.8
                    assert page.evaluate('document.documentElement.scrollWidth') <= width
                    block=page.locator('#long-schema');expect(block).not_to_be_visible()
                    expect(block).to_have_attribute('tabindex','0')
                    expect(page.locator('#explicit-code')).to_have_attribute('tabindex','-1')
                    expect(page.locator('#already-code')).to_have_attribute('tabindex','0')
                    summary=page.locator('#code-details > summary');summary.focus();summary.press('Enter');expect(block).to_be_visible()
                    summary.press('Tab');expect(block).to_be_focused()
                    assert block.evaluate('n=>n.scrollHeight>n.clientHeight+100')
                    assert block.evaluate("n=>getComputedStyle(n).outlineStyle!=='none'&&parseFloat(getComputedStyle(n).outlineWidth)>0")
                    block.press('PageDown');deadline=time.monotonic()+3
                    while block.evaluate('n=>n.scrollTop')<=0 and time.monotonic()<deadline:page.wait_for_timeout(25)
                    assert block.evaluate('n=>n.scrollTop')>0
                    page.wait_for_timeout(300)
                    before=block.evaluate('n=>n.scrollTop')
                    page.evaluate('window.originalCode=document.getElementById("long-schema");keyboardFixture.render()')
                    expect(block).to_be_focused()
                    assert block.evaluate('n=>n===window.originalCode&&n.scrollTop')==before
                    assert block.evaluate('n=>n.textContent===keyboardFixture.text')
                    expect(page.locator('#explicit-code')).to_have_attribute('tabindex','-1')
                    assert not page.evaluate('cspErrors') and not errors,(page.evaluate('cspErrors'),errors)
                    page.close()
            finally: browser.close()
    finally:
        server.shutdown();server.server_close();worker.join(2)
