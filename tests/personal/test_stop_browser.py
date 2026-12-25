"""Exercise the packaged Personal console against an isolated normal local queue."""
import asyncio,json,os,socket
from pathlib import Path
from threading import Event,Thread
import pytest
from hypercorn.asyncio import serve
from hypercorn.config import Config
from playwright.sync_api import sync_playwright
from spl.personal import control,new_id
from .test_chat_queue_lifecycle import accepted_chat,python_service
from .test_local_control import LocalAuth,create_local_app
from .browser_test_support import chrome_options

@pytest.mark.parametrize('width',[1440,375])
def test_queue_stop_after_disconnect(accepted_chat,width):
    if os.environ.get("EXPECTED_SRC"):
        assert Path(control.__file__).resolve().is_relative_to(Path(os.environ["EXPECTED_SRC"]))
    x=accepted_chat
    s=x.s
    s.experience.setup(dict(step=0,action='dismiss'))
    cid=x.chat['id']
    rid=s.chats.send(cid,dict(text='Confirm stop once',operation_id=new_id()))['active']
    addr=Config()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        host='127.0.0.1:'+str(sock.getsockname()[1])
    addr.bind=[host]
    origin='http://'+host
    auth=LocalAuth(s.store.installation_id,new_id(),origin)
    api=create_local_app(s,auth)
    done=Event()
    async def close():
        while not done.is_set():await asyncio.sleep(.025)
    server=Thread(target=lambda:asyncio.run(serve(api,addr,shutdown_trigger=close)))
    server.start()
    report=dict(width=width,base=str(Path(control.__file__).parent),stage='starting',posts=[],errors=[])
    try:
        with sync_playwright() as driver:
            browser=driver.chromium.launch(headless=True,**chrome_options(),args=['--disable-background-networking','--no-first-run'])
            try:
                ctx=browser.new_context(color_scheme='dark',viewport=dict(width=width,height=920),has_touch=width==375,service_workers='block',accept_downloads=False)
                ctx.route("**/*",lambda rt:rt.continue_() if rt.request.url.startswith(origin+'/') else rt.abort())
                data=dict(code=auth.issue_code(),installation_id=auth.installation,generation=auth.generation)
                assert ctx.request.post(origin+'/personal/v1/bootstrap/exchange',headers={'Origin':origin},data=data).ok
                for name in ('chat.js','chat-queue.js'):
                    assert ctx.request.get(origin+'/assets/local/'+name).body()==(Path(control.__file__).parent/'console/local'/name).read_bytes()
                page=ctx.new_page()
                page.set_default_timeout(7000)
                page.on('pageerror',lambda err:report['errors'].append(err.name))
                page.on('request',lambda r:report['posts'].append(r.post_data_json) if r.url.endswith('/stop') and r.method=='POST' else None)
                page.goto(origin+'/#chat/'+cid)
                btn=page.locator('[data-chat=stop]:visible').first
                check=page.locator('[data-chat=stop-check]:visible').first
                def press(b):
                    b.scroll_into_view_if_needed()
                    if width==375:b.tap()
                    else:b.focus();b.press('Enter')
                btn.wait_for()
                assert btn.get_attribute('data-request-id')==rid
                page.route('**/chats/'+cid+'/stop',lambda req:req.abort(),times=1)
                press(btn)
                check.wait_for()
                assert not x.cancels
                with page.expect_response(lambda r:r.url.endswith('/chats/'+cid) and r.request.method=='GET'):
                    press(check)
                check.wait_for()
                page.wait_for_function("()=>!!document.querySelector('button[data-chat=stop]:not(:disabled)')")
                report.update(stage='checked',label=btn.get_attribute('aria-label'),warning=page.locator('.chat-queue').last.inner_text())
                assert check.is_visible() and btn.is_enabled() and btn.get_attribute('data-request-id')==rid
                assert not x.cancels and len(report['posts'])==1
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                with page.expect_response(lambda r:r.url.endswith('/stop') and r.request.method=='POST') as ack:
                    press(btn)
                assert ack.value.status==200
                assert report['posts']==[{'request_id':rid}]*2 and x.cancels==[rid]
                assert x.records[rid]['state']=='cancelling'
                x.records[rid].update(state='cancelled',request_end_confirmed=True)
                page.locator('[data-chat=stop]:visible').first.wait_for(state='detached')
                m=s.chats.get(cid)['messages'][-1]
                assert m['state']=='cancelled' and m['end_confirmed'] and m['request_id']==rid and not report['errors']
                report.update(stage='complete',request=rid,cancels=x.cancels,terminal=m['state'],end=m['end_confirmed'])
            finally:browser.close()
    finally:
        done.set();server.join(8)
        report['stopped']=not server.is_alive()
        (Path(os.environ.get('HARNESS_EVIDENCE',str(s.store.home)))/('queue-'+str(width)+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
        assert report['stopped']
