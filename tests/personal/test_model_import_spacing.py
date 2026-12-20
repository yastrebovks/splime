"""Production import and measurement actions keep readable spacing."""
from .browser_test_support import chrome_options
def test_import_progress_actions_and_sections_remain_separate_at_desktop_and_375():
    import functools
    import sys
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from threading import Thread
    from playwright.sync_api import sync_playwright, expect
    import spl.personal
    from spl.personal.control import CONTENT_SECURITY_POLICY

    module=r'''
import {ModelImportScreen} from '/console/local/model-import.js';
import {TaskWorkspace} from '/console/local/task-workspace.js';
const root=document.getElementById('import-fixture');
window.importSpacing=function(kind){
 const s=new ModelImportScreen({},{});s.draft.name='Separate imported variant';s.draft.license='Apache-2.0';
 if(kind==='upload'){
  s.selectedFile={name:'Exact_component_'+('v'.repeat(120))+'.gguf',bytes:1000};s.uploadId='upload';s.uploadState={state:'uploading',bytes:1000,completed_bytes:500};s.uploadProgress=.5;s.uploadStage='Transferring file';s.busy=true;
 }else{
  s.job={id:'import',name:'Separate imported variant',state:'copying',completed_bytes:500,total_bytes:1000,transfer_state:'copying files',profile:{id:'imported',kind:'chat',approval_notice:'Runtime compatibility is unmeasured.',license:'Apache-2.0',lineage_status:'Owner supplied provenance'}};
  s.review={id:'review',digest:'digest',notice:'Review the exact source before importing.',license:'Apache-2.0',total_bytes:1000,files:[{filename:'chosen.gguf',role:'weights',bytes:1000}]};
 }
 root.innerHTML=s.page();document.documentElement.dataset.ready=kind;
};
window.measurementSpacing=function(kind,task){
 const q=({stale:{stale:true},checking:{state:'checking',reason:'The accepted check is still running.',end_confirmed:false},failed:{state:'failed',reason:'The runtime check failed.',end_confirmed:true},success:{state:'succeeded',end_confirmed:true,metrics:{probes:[{seconds:1.5,peak_memory_bytes:1024,memory_measurement:'Observed on this computer',synthetic_sanity_only:true}]}},empty:{state:'succeeded',end_confirmed:true,metrics:{probes:[]}}})[kind.replace('saved-','')];
 const s=new TaskWorkspace({},{}),model={id:'exact',title:'Installed model',state:'ready',tasks:task?{'vision.describe':{}}:{chat:{}},publisher:'Publisher',revision:'fixed',engine:{id:'llama.cpp',min_release:'pinned'},placement:{host:{metal:true}},languages:['en'],good_for:[],limitations:[],components:[],license_details:{summary:'Terms',url:'https://example.test/license'},qualification:q,task_qualifications:{'vision.describe':q}};
 if(kind.startsWith('saved-'))s.measurements.set('exact|'+(task?'vision.describe':''),{profile:'exact',id:'accepted',job:q,error:kind==='saved-failed'?'Status needs checking. The saved measurement is kept.':''});
 root.innerHTML=s.modelDetail(model);document.documentElement.dataset.ready=kind;
};importSpacing('upload');
'''
    html=b'''<!doctype html><html lang="en" data-theme="dark"><meta charset="utf-8"><title>Import spacing fixture</title><link rel="stylesheet" href="/console/styles.css"><link rel="stylesheet" href="/console/local/local.css"><link rel="stylesheet" href="/console/local/density.css"><body class="personal-density"><main class="local-stack" id="import-fixture"></main><script type="module" src="/import-spacing.js"></script></body></html>'''
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=='/':raw,kind=html,'text/html'
            elif self.path=='/import-spacing.js':raw,kind=module.encode(),'text/javascript'
            elif self.path=='/favicon.ico':self.send_response(204);self.end_headers();return
            else:return super().do_GET()
            self.send_response(200);self.send_header('Content-Security-Policy',CONTENT_SECURITY_POLICY);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(Path(spl.personal.__file__).parent)));worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,**chrome_options())
            try:
                for width in (1440,375):
                    page=browser.new_page(viewport={'width':width,'height':1000});errors=[]
                    page.on('pageerror',lambda error:errors.append(str(error)))
                    page.on('console',lambda message:errors.append(message.text) if message.type=='error' else None)
                    response=page.goto('http://127.0.0.1:'+str(server.server_port));assert response.headers['content-security-policy']==CONTENT_SECURITY_POLICY
                    expect(page.locator('html')).to_have_attribute('data-ready','upload')
                    check=page.get_by_role('button',name='Check saved transfer status').bounding_box();cancel=page.get_by_role('button',name='Cancel file transfer',exact=True).bounding_box()
                    assert cancel['x']>=check['x']+check['width']+8 or cancel['y']>=check['y']+check['height']+8
                    progress=page.get_by_role('progressbar').bounding_box();group=page.get_by_role('button',name='Check saved transfer status').locator('..').bounding_box()
                    assert group['y']>=progress['y']+progress['height']+8
                    assert progress['width']>=page.locator('#native-model-import-preview').bounding_box()['width']-2
                    page.evaluate("importSpacing('saved')");expect(page.locator('html')).to_have_attribute('data-ready','saved')
                    saved=page.get_by_role('region',name='Saved import')
                    progress=saved.get_by_role('progressbar').bounding_box();cancel=saved.get_by_role('button',name='Cancel import',exact=True).bounding_box()
                    assert cancel['y']>=progress['y']+progress['height']+8
                    assert progress['width']>=saved.bounding_box()['width']-2
                    review=page.get_by_role('region',name='Import review').bounding_box();preview=page.locator('#native-model-import-preview').bounding_box()
                    assert review['y']>=preview['y']+preview['height']+20
                    history=page.get_by_role('heading',name='Saved imports',exact=True).bounding_box();saved_box=saved.bounding_box()
                    assert history['y']>=saved_box['y']+saved_box['height']+20
                    for button in page.locator('.model-import-actions > button').all():assert button.bounding_box()['width']<=width-24
                    for task in (True,False):
                        for kind in ('none','stale','checking','failed','success','empty','saved-none','saved-stale','saved-checking','saved-failed','saved-success'):
                            page.evaluate('([kind,task])=>measurementSpacing(kind,task)',[kind,task])
                            expect(page.locator('html')).to_have_attribute('data-ready',kind)
                            geometry=page.evaluate('''()=>[...document.querySelectorAll('[data-tm="qualify-task"],[data-tm="qualify"],[data-tm="measure-status"]')].map(button=>{
 const section=button.closest('section'),walker=document.createTreeWalker(section,NodeFilter.SHOW_TEXT),texts=[];let node;
 while(node=walker.nextNode())if(node.textContent.trim()&&!node.parentElement.closest('button,details')&&(node.compareDocumentPosition(button)&Node.DOCUMENT_POSITION_FOLLOWING)){const range=document.createRange();range.selectNodeContents(node);texts.push(range.getBoundingClientRect());}
 const previous=texts.at(-1),box=button.getBoundingClientRect();return {action:button.dataset.tm,gap:previous?Math.max(box.top-previous.bottom,box.left-previous.right):-1,width:box.width};})''')
                            assert geometry and all(row['gap']>=7.5 for row in geometry),(width,task,kind,geometry)
                            assert all(row['width']<=width-24 for row in geometry),(width,task,kind,geometry)
                            assert page.evaluate('document.documentElement.scrollWidth')<=width,(width,task,kind)
                    assert page.evaluate('document.documentElement.scrollWidth')<=width
                    assert not errors,errors
                    page.close()
            finally:browser.close()
    finally:server.shutdown();server.server_close();worker.join(2)
