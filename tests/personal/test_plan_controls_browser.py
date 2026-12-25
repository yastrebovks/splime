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
def test_guidance(accepted_chat,width,monkeypatch):
    from copy import deepcopy
    from spl.personal import task_chat
    from spl.personal.interface_languages import languages
    tag=os.environ.get('PHASE','test')
    out=Path(os.environ['HARNESS_EVIDENCE'])
    light=width==375
    assert Path(control.__file__).is_relative_to(os.environ['EXPECTED_SRC'])
    x=accepted_chat
    s=x.s
    languages(s.store,{'select':'ru'})
    s.experience.setup(dict(step=0,action='dismiss'))
    s.experience.preferences(dict(theme='light' if light else 'dark'))
    view=s.chats.create({'backend':'local','model':'qwen3.5-4b','task_mode':True})
    cid=view['id']
    t=view['task']


    title='Подготовка чек-листа'
    rows=[]; choices={}
    for i,goal in enumerate(['Прочитать файл','Убрать дубли','Поставить срочные дела в начало','Оформить каждое дело строкой списка','Перенести завершённые дела в конец'],1):
        sid=f'stage{i}';prev=f'stage{i-1}'
        rows.append(dict(id=sid,goal=goal,expected='Список дел',depends=[prev] if i>1 else [],
            bindings=dict(task=dict(value=goal),source=dict(step=dict(id=prev,output='text' if i>2 else 'result'))) if i>1 else {'file':dict(field='file1')}))
        if i!=5:
            choices[sid]=dict(kind='function' if i in [1,4] else 'text',name='Чтение документа' if i==1 else 'stage4' if i==4 else 'GPT-OSS 120B · MXFP4',version=2,outputs={'result':'array'} if i==4 else {'text':'string'} if i>1 else {'result':'string'})
    t.update(phase='choose',revision=64,accepted=7,edition=7,history=[],files=[],choices=choices,plan=dict(title=title,steps=rows),studio_revision=1,process_id=new_id(),
        searches=dict(stage5=dict(proof='search',items=[],usable_count=0,count=0)),decisions=[dict(action=a,edition=7) for a in ('approve','use','helper','helper','create','connect')])
    def msg(action,seconds,stage):
        return dict(id=new_id(),agent_run_id=new_id(),action=action,role='assistant',state='succeeded',end_confirmed=True,content=stage or title,duration_seconds=seconds,
            task_event=dict(kind='draft' if stage else 'plan',edition=7 if stage!='stage5' else 6,position=4 if stage=='stage4' else 5 if stage else None,step_goal=rows[int(stage[-1])-1]['goal'] if stage else '',count=5),
            trace=[dict(type='model',elapsed_seconds=1.7),dict(type='stop')])
    view.update(title=title,dialogue={'response_language':'ru'},messages=[msg('create',6.4,'stage5'),msg('replan',20.1,''),msg('create',39.9,'stage4')])
    view['task_guidance']=dict(proof='signature',ports=['text'],issue=dict(kind='port',position=4,consumer=5,actual='array',expected='text'),restore=[4,5],model='GPT-OSS 120B')
    real=s.chats.get
    def read(identity,**kwargs):
        if identity==cid:return deepcopy(view)
        return real(identity,**kwargs)
    monkeypatch.setattr(s.chats,'get',read)
    def command(chats,entity,body):
        assert entity==cid and body['action']=='restore_helpers' and body['proof']=='signature'
        assert body['edition']==body['base']==7 and body['revision']==64 and body['task_id']==t['id']
        t.update(phase='ready',revision=65)
        t['decisions'].append(dict(action='restore_helpers',edition=7,positions=[4,5]))
        for k in ['stage4','stage5']:choices[k]=deepcopy(choices['stage2'])
        view['task_guidance']={}
        return deepcopy(view)
    monkeypatch.setattr(task_chat,'command',command)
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
                for name in ('chat.js','task-chat.js'):
                    assert ctx.request.get(origin+'/assets/local/'+name).body()==(Path(control.__file__).parent/'console/local'/name).read_bytes()
                page=ctx.new_page()
                page.set_default_timeout(12000)
                page.on('pageerror',lambda err:report['errors'].append(err.name))
                page.on('request',lambda r:report['posts'].append(r.post_data_json) if ('/chats/'+cid+'/' in r.url) and r.method=='POST' else None)
                page.goto(origin+'/#chat/'+cid)




                pane=page.locator('#chat-transcript')
                panel=page.locator('.plan-panel')
                panel.wait_for()
                pane.evaluate('el=>el.scrollTop=0')
                page.evaluate('document.fonts.ready')
                def snap(name):
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    assert pane.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
                    if tag in ('baseline','preview-ui','sample'):
                        pane.screenshot(path=str(out/f'{name}-{width}.png'))
                snap('history')
                events=page.locator('.plan-event')
                assert events.count()==3
                assert 'План' in events.nth(1).inner_text() or 'план' in events.nth(1).inner_text()
                assert 'для шага 4' in events.last.inner_text()
                assert 'Шаг 4 возвращает список.' in panel.inner_text()
                assert not panel.locator('[data-chat=solve-run]').count()
                assert not panel.locator('[data-chat=solve-create][data-key=function]').count()
                events.last.locator('summary').press('Enter')
                assert events.last.locator('.plan-event-body').is_visible()
                assert 'Ответ модели' in events.last.inner_text()
                events.last.locator('summary').press('Space')
                assert not events.last.locator('.plan-event-body').is_visible()
                page.reload()
                action=panel.locator('[data-chat=solve-restore_helpers]')
                action.wait_for()
                if tag=='installed-check':
                    page.evaluate('document.fonts.ready')
                    pane.screenshot(path=str(out/f'fix-{width}.png'))
                assert action.evaluate('el=>el.getBoundingClientRect().top>=document.getElementById("chat-transcript").getBoundingClientRect().top-1')
                assert action.evaluate('el=>el.getBoundingClientRect().bottom<=document.getElementById("chat-transcript").getBoundingClientRect().bottom+2')
                assert not report['posts'] and not report['errors']
                action.click()
                run=panel.locator('[data-chat=solve-run]')
                run.wait_for()
                assert run.inner_text()=='Запустить план'
                assert '4, 5' in panel.locator('.plan-receipt').inner_text()
                assert run.evaluate('el=>el.getBoundingClientRect().bottom<=document.getElementById("chat-transcript").getBoundingClientRect().bottom+2')
                if tag=='preview-ui':snap('ready')
                page.reload()
                run.wait_for()
                panel.locator('.plan-decisions>summary').press('Enter')
                assert 'Восстановлены текстовые шаги · 4, 5' in panel.inner_text()
                assert len(report['posts'])==1 and report['posts'][0]['action']=='restore_helpers'
                assert not report['errors']
                report.update(stage='complete')
            finally:browser.close()
    finally:
        done.set();server.join(8)
        report['stopped']=not server.is_alive()
        (out/('action-'+str(width)+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
        assert report['stopped']
