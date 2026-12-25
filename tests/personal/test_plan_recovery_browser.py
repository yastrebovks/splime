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
def test_recovery_locations(accepted_chat,width,monkeypatch):
    from copy import deepcopy
    from spl.personal import task_chat
    from spl.personal.interface_languages import languages
    tag=os.environ.get('PHASE','test')
    out=Path(os.environ['HARNESS_EVIDENCE'])
    before=tag in ('original','audit-replay')
    light=width==375 if not before else True
    assert Path(control.__file__).is_relative_to(os.environ['EXPECTED_SRC'])
    x=accepted_chat
    s=x.s
    languages(s.store,{'select':'ru'})
    s.experience.setup(dict(step=0,action='dismiss'))
    s.experience.preferences(dict(theme='light' if light else 'dark'))
    view=s.chats.create({'backend':'local','model':'qwen3.5-4b','task_mode':True})
    cid=view['id']
    t=view['task']

    t.update(id=new_id(),phase='clarify',revision=5,history=[],files=[],choices={},plan=dict(title='Задача',steps=[]))
    view.update(title='Обработка',dialogue={'response_language':'ru'},recovery=dict(reason='invalid',attempt=new_id(),
       actions=['replan','edit','new'],missing=[],issues=[dict(code='language',path='$.stages[1].expected'),dict(code='language',path='$.stages[4].expected')],
       draft=[],remaining=0,files=0,answers=1,corrections=1,runs=0))
    real=s.chats.get
    def read(identity,**kwargs):
        if identity==cid:return deepcopy(view)
        return real(identity,**kwargs)
    monkeypatch.setattr(s.chats,'get',read)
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
                ctx=browser.new_context(color_scheme='light' if light else 'dark',viewport=dict(width=width,height=980 if light else 1080),has_touch=width==375,service_workers='block',accept_downloads=False)
                ctx.route("**/*",lambda rt:rt.continue_() if rt.request.url.startswith(origin+'/') else rt.abort())
                data=dict(code=auth.issue_code(),installation_id=auth.installation,generation=auth.generation)
                assert ctx.request.post(origin+'/personal/v1/bootstrap/exchange',headers={'Origin':origin},data=data).ok
                for name in ('chat.js','task-recovery.js'):
                    assert ctx.request.get(origin+'/assets/local/'+name).body()==(Path(control.__file__).parent/'console/local'/name).read_bytes()
                page=ctx.new_page()
                page.set_default_timeout(12000)
                page.on('pageerror',lambda err:report['errors'].append(err.name))
                page.on('request',lambda r:report['posts'].append(r.post_data_json) if ('/chats/'+cid+'/' in r.url) and r.method=='POST' else None)
                page.goto(origin+'/#chat/'+cid)



                panel=page.locator('.solve-panel.recovery')
                panel.wait_for()
                assert 'Правка не применена' in panel.inner_text()
                assert 'Ожидаемый результат» · шаги 2, 5' in panel.inner_text()
                panel.locator('summary').click()
                assert 'Шаг 5' in panel.inner_text()
                assert 'Повторить составление плана' in panel.inner_text()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                if tag=='preview-screen':panel.screenshot(path=str(out/f'lang-{width}.png'))
                view['recovery']['issues']=[dict(code='semantic_discard',path='$.steps.finish',source_number=2,step_number=4)]
                page.reload()
                panel.wait_for()
                assert 'Шаг 2 исключает записи, которые нужны на шаге 4.' in panel.inner_text()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                assert not report['posts'] and not report['errors']
                if tag=='preview-screen':panel.screenshot(path=str(out/f'flow-{width}.png'))
                report.update(stage='complete')
            finally:browser.close()
    finally:
        done.set();server.join(8)
        report['stopped']=not server.is_alive()
        (out/('recovery-'+str(width)+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
        assert report['stopped']
