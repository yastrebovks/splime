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
@pytest.mark.parametrize('mode',['normal','planner','visible'])
def test_chat_activity(accepted_chat,width,mode,monkeypatch):
    if os.environ.get("EXPECTED_SRC"):
        assert Path(control.__file__).resolve().is_relative_to(Path(os.environ["EXPECTED_SRC"]))
    x=accepted_chat
    s=x.s
    if os.environ.get('PHASE')!='screen':
        from spl.personal.interface_languages import languages
        languages(s.store,{'select':'ru'})
    s.experience.setup(dict(step=0,action='dismiss'))
    cid=x.chat['id']
    rid=s.chats.send(cid,dict(text='Confirm stop once',operation_id=new_id()))['active']
    if mode=='planner':
        from .test_task_fixes4 import send, call, plan, step
        x.records[rid].update(state='succeeded',request_end_confirmed=True)
        s.chats.get(cid)
        monkeypatch.setattr(s.agents,'_launch',lambda _:None)
        task=s.chats.create({'backend':'local','model':'qwen3.5-4b','task_mode':True})
        cid=task['id']
        key=send(s,task,'Составь план')
        s.agents._update(key,state='running',phase='model',active={'kind':'model','id':rid})
        x.records[rid].update(state='generating',request_end_confirmed=False)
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
                page.set_default_timeout(12000)
                page.on('pageerror',lambda err:report['errors'].append(err.name))
                page.on('request',lambda r:report['posts'].append(r.post_data_json) if r.url.endswith('/stop') and r.method=='POST' else None)
                page.goto(origin+'/#chat/'+cid)

                folder=Path(os.environ.get('HARNESS_EVIDENCE',str(s.store.home)))
                prefix=mode+'-'+str(width)
                history=[]
                def see(code,badge,ack=False):
                    marker=page.locator(f'[data-activity="{code}"]')
                    marker.wait_for()
                    assert marker.count()==1 and marker.get_attribute('data-signal')==badge
                    expected='/assets/local/activity-'+badge+'.svg'
                    assert page.locator('link[rel=icon]').get_attribute('href')==('/assets/assets/favicon.png' if ack else expected)
                    assert ctx.request.get(origin+expected).ok
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    assert marker.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().bottom<=innerHeight")
                    if os.environ.get('PHASE')!='screen':
                        assert any('А'<=x<='я' for x in marker.inner_text()),marker.inner_text()
                    history.append((code,marker.inner_text(),badge))
                if mode=='visible':
                    import time
                    see('queued','pause')
                    x.records[rid].update(state='succeeded',text='Done',request_end_confirmed=True)
                    see('done','done')
                    started=time.monotonic()
                    page.wait_for_function('''()=>document.querySelector("link[rel=icon]").getAttribute("href")==="/assets/assets/favicon.png"''',timeout=24500)
                    report['elapsed']=time.monotonic()-started
                    assert 19<=report['elapsed']<24
                    see('done','done',ack=True)
                    page.reload()
                    see('done','done',ack=True)
                elif mode=='normal':
                    see('queued','pause')
                    x.records[rid].update(state='loading')
                    see('loading','wait')
                    x.records[rid].update(state='generating')
                    see('waiting','wait')
                    if os.environ.get('PHASE')=='installed-activity':page.screenshot(path=str(folder/(prefix+'.png')))
                    x.records[rid].update(text='One',output_tokens=1)
                    see('generating','model')
                    page.route('**/chats/'+cid,lambda rt:rt.abort(),times=1)
                    see('offline','alert')
                    see('generating','model')
                    # Exercise the same visibility lifecycle in headless Chrome.
                    page.evaluate('''()=>{Object.defineProperty(document,'visibilityState',{configurable:true,get:()=> 'hidden'});document.dispatchEvent(new Event('visibilitychange'))}''')
                    x.records[rid].update(text='One two',state='succeeded',request_end_confirmed=True)
                    page.wait_for_function('''()=>document.querySelector("link[rel=icon]").getAttribute("href").endsWith("activity-done.svg")''')
                    page.evaluate('''()=>{delete document.visibilityState;document.dispatchEvent(new Event('visibilitychange'))}''')
                    assert page.locator('link[rel=icon]').get_attribute('href')=='/assets/assets/favicon.png'
                    see('done','done',ack=True)
                    assert not s.chats.get(cid)['active'] and len(x.calls)==1
                else:
                    see('waiting','wait')
                    x.records[rid].update(text='PRIVATE PLANNER WIRE',reasoning='HIDDEN')
                    see('generating','model')
                    assert 'PRIVATE PLANNER WIRE' not in page.locator('body').inner_text()
                    assert 'PRIVATE PLANNER WIRE' not in json.dumps(s.chats.get(cid))
                    assert 'activity' not in s.chats._read(cid)
                    x.records[rid].update(state='succeeded',request_end_confirmed=True)
                    s.agents._update(key,active=None,phase='tools',tool_index=0,calls=[call('plan_task',**plan(step(0)))])
                    see('planning','run')
                    if os.environ.get('PHASE')=='installed-activity':page.screenshot(path=str(folder/(prefix+'.png')))
                    def bad(entity):raise AttributeError('Private value')
                    monkeypatch.setattr(s.agents,'_tools',bad)
                    with pytest.raises(AttributeError):s.agents._runner(key)
                    see('failed','alert')
                    assert 'Private value' not in page.locator('body').inner_text()
                    assert not s.chats.get(cid)['active'] and page.locator('#chat-message').is_enabled()
                page.goto(origin+'/#chat?view=list')
                page.wait_for_function('''()=>document.querySelector("link[rel=icon]").getAttribute("href")==="/assets/assets/favicon.png"''')
                assert not report['posts'] and not report['errors']
                report.update(stage='complete',states=history)
            finally:browser.close()
    finally:
        done.set();server.join(8)
        report['stopped']=not server.is_alive()
        (Path(os.environ.get('HARNESS_EVIDENCE',str(s.store.home)))/('activity-'+mode+'-'+str(width)+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
        assert report['stopped']
