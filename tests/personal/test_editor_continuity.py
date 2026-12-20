"""All data-addressed editors retain input focus through changing shell content."""
from .browser_test_support import chrome_options
import functools
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from playwright.sync_api import sync_playwright,expect
import spl.personal
from spl.personal.control import CONTENT_SECURITY_POLICY


def test_typing_caret_file_and_disclosure_survive_editor_updates(tmp_path):
    module=r'''
import {patchContent} from '/console/ui/patchContent.js';
import {captureRenderContinuity,restoreRenderContinuity} from '/console/ui/renderContinuity.js';
const root=document.querySelector('main');const values={};let tick=0;
const addresses=['data-process-key="source.name"','data-process-key="source.value"','data-agent-field="instructions"','data-process-value="1" data-step="left" data-port="value"','data-process-value="1" data-step="right" data-port="value"','data-chat-setting="context_tokens"','name="dependency"'];
function render(){
 const continuity=captureRenderContinuity(document,window);
 patchContent(root,`<section data-render-key="editor"><h2>Editor</h2>${tick%2?'<p role="status">Draft changed</p>':''}<div class="fields">${addresses.map((a,i)=>`<label>${i}<textarea ${a}>${values[i]||''}</textarea></label>`).join('')}<label>File<input id="file" type="file"></label><details data-render-key="help"><summary>Help</summary><p>Keep open</p></details></div></section>`);
 restoreRenderContinuity(document,window,continuity);
}
root.addEventListener('input',e=>{const index=[...root.querySelectorAll('textarea')].indexOf(e.target);if(index>=0){values[index]=e.target.value;tick++;render();}});
window.fixture={render,values};render();document.documentElement.dataset.ready='1';
'''
    html=b'<!doctype html><meta charset="utf-8"><main></main><script type="module" src="/fixture.js"></script>'
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=='/':raw,kind=html,'text/html'
            elif self.path=='/fixture.js':raw,kind=module.encode(),'text/javascript'
            else:return super().do_GET()
            self.send_response(200);self.send_header('Content-Security-Policy',CONTENT_SECURITY_POLICY);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(Path(spl.personal.__file__).parent)))
    worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,**chrome_options())
            try:
                for width in (1440,375):
                    page=browser.new_page(viewport={'width':width,'height':900});errors=[]
                    page.on('pageerror',lambda error:errors.append(str(error)))
                    page.goto('http://127.0.0.1:'+str(server.server_port));page.wait_for_selector('html[data-ready="1"]')
                    page.locator('#file').set_input_files({'name':'sample.xlsx','mimeType':'application/octet-stream','buffer':b'fixture'})
                    page.locator('summary').click()
                    for index in range(7):
                        field=page.locator('textarea').nth(index);field.focus();field.press_sequentially('Name Русский 123',delay=10)
                        expect(field).to_be_focused();expect(field).to_have_value('Name Русский 123')
                        field.evaluate('e=>e.setSelectionRange(5,5)');field.press_sequentially('XY',delay=10)
                        expect(field).to_be_focused();expect(field).to_have_value('Name XYРусский 123')
                        assert field.evaluate('e=>e.selectionStart')==7
                    assert page.locator('#file').evaluate('e=>e.files[0].name')=='sample.xlsx'
                    assert page.locator('details').evaluate('e=>e.open')
                    assert not errors,errors
                    page.close()
            finally:browser.close()
    finally:server.shutdown();server.server_close();worker.join(2)
