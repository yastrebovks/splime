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
def test_task_flow(accepted_chat,width,monkeypatch):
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
    rid=new_id()
    titles=['Извлечь текст встречи из файла','Удалить дубли и сохранить порядок','Переместить срочные дела в начало списка','Преобразовать строки в пункты списка','Собрать итоговый чек-лист']
    results=['Протокол встречи с командой','Уникальные поручения','Сначала срочные поручения','Текстовый чек-лист','- [ ] Согласовать сроки с командой\n- [ ] Подготовить черновик предложения']
    rows=[];choices={};summary=[]
    for i,title in enumerate(titles):
        k='stage'+str(i+1)
        value=title+'. Сохранить исходный порядок элементов.\n'+results[i]
        rows.append(dict(id=k,goal=title,expected=results[i],bindings={'task':{'value':value}} if i else {'file':{'field':'file1'}},depends=['stage'+str(i)] if i else []))
        choices[k]=dict(name='GPT-OSS 120B · imported MXFP4' if i else 'QA · Извлечь текст встречи из файла',version=1,kind='text' if i else 'function')
        summary.append(dict(id=k,state='succeeded',end_confirmed=True,parameters={'task':value} if i else {},excerpt=results[i]))
    title='Чек-лист после встречи'
    run=dict(id=rid,process_id=new_id(),version=1,files=['chores.txt'])
    t.update(id=new_id(),phase='succeeded',revision=2,process_id=run['process_id'],history=[],summary=summary,run_id=rid,runs=[run],plan=dict(title=title,steps=rows),files=[dict(field='file1',name='chores.txt')],choices=choices,save_form=dict(run_id=rid,outputs=list(choices),parameters=[k+'.task' for k in list(choices)[1:]],files=[dict(id='file1',label='Файл',rules=[])]))
    view.update(title=title,task=t,dialogue={'response_language':'ru'})
    real=s.chats.get
    def read(identity,**kwargs):
        if identity==cid:return deepcopy(view)
        return real(identity,**kwargs)
    monkeypatch.setattr(s.chats,'get',read)
    commands=[]
    def submit(chats,identity,v):
        assert identity==cid
        commands.append(v)
        if v['action']=='save':
            assert v['run_id']==rid and v['outputs']
            t.update(phase='saved',published=dict(name=v['name'],version=2,pinned=False,outputs=v['outputs'],
               columns={'file1':[]},fields=[dict(id='file1',label='Документ',type='file'),dict(id='format',label='Формат',type='string',default='Чек-лист')],replay=dict(known=True,model_steps=[choices['stage2']['name']]*4)))
        elif v['action']=='repeat':
            t.update(phase='running',run_id=new_id(),summary=[dict(x,state='succeeded' if i<2 else 'running' if i==2 else 'pending',end_confirmed=i<2,excerpt=x['excerpt'] if i<2 else '') for i,x in enumerate(summary)])
            t['runs'].append(dict(run,id=t['run_id'],version=2))
        else:raise AssertionError(v['action'])
        t['revision']+=1
        return deepcopy(view)
    monkeypatch.setattr(task_chat,'command',submit)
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
                for name in ('chat.js','chat-queue.js'):
                    assert ctx.request.get(origin+'/assets/local/'+name).body()==(Path(control.__file__).parent/'console/local'/name).read_bytes()
                page=ctx.new_page()
                page.set_default_timeout(12000)
                page.on('pageerror',lambda err:report['errors'].append(err.name))
                page.on('request',lambda r:report['posts'].append(r.post_data_json) if r.url.endswith('/stop') and r.method=='POST' else None)
                page.goto(origin+'/#chat/'+cid)


                def snap(sel,name):
                    target=page.locator(sel).first
                    target.wait_for()
                    target.evaluate('el=>el.scrollIntoView({block:"start"})')
                    page.wait_for_timeout(230)
                    report[name]=target.evaluate('el=>({w:el.clientWidth,sw:el.scrollWidth,top:el.getBoundingClientRect().top})')
                    if tag=='original' or tag=='flow-final' or tag=='audit-replay' and name=='03-replay':
                        page.screenshot(path=str(out/(name+'-'+str(width)+'.png')))
                page.locator('.solve-save').wait_for()
                if not before:
                    page.locator('.usage-notice button').click()
                    page.locator('.usage-notice').wait_for(state='hidden')
                    assert page.locator('html').get_attribute('data-theme')==('light' if light else 'dark')
                if before:
                    snap('.solve-panel','01-result')
                else:
                    if width==1440:snap('.solve-panel','01-result')
                    steps=page.locator('.flow-list > li')
                    assert steps.count()==5 and page.locator('[data-tone="complete"]').count()>=5
                    assert page.locator('.flow-list summary').first.is_visible()
                    assert not page.locator('.flow-list summary').evaluate_all('els=>els.some(el=>el.innerText.includes("task ="))')
                    assert page.locator('.flow-list .flow-status').evaluate_all('els=>els.every(el=>el.scrollWidth<=el.clientWidth+1)')
                    last=steps.last
                    assert last.locator('pre').first.is_visible()
                    steps.first.locator('summary').focus()
                    page.keyboard.press('Enter')
                    assert steps.first.locator('pre').first.is_visible()
                    page.keyboard.press('Enter')
                toggle=page.locator('.solve-save > summary')
                assert toggle.count()==1
                toggle.click()
                page.locator('#solve-name').wait_for()
                snap('.solve-save' if before or width==1440 else '.flow-outputs','02-save')
                outputs=page.locator('[name=solve-output]')
                report['outputs']=outputs.count()
                if not before:assert outputs.count()==5
                if not before:
                    assert page.locator('.flow-output').count()==5
                    gaps=outputs.evaluate_all('els=>els.map(el=>el.nextElementSibling.getBoundingClientRect().left-el.getBoundingClientRect().right)')
                    report['checkbox_gaps']=gaps
                    assert min(gaps)>=8
                    assert all(outputs.nth(i).is_checked() for i in range(5))
                    page.locator('[data-chat=solve-final-only]').click()
                    assert [outputs.nth(i).is_checked() for i in range(5)]==[False]*4+[True]
                    outputs.last.uncheck()
                    assert page.locator('[data-flow-required]').is_visible()
                    assert page.locator('[data-chat=solve-save]').is_disabled()
                    page.locator('[data-chat=solve-select-all]').click()
                    assert all(outputs.nth(i).is_checked() for i in range(5))
                    page.locator('[data-chat=solve-final-only]').click()
                    page.locator('[name=solve-param]').first.check()
                    assert page.locator('[data-parameter-label]').first.is_visible()
                    page.locator('[data-parameter-label]').first.fill('Формат')
                page.locator('[data-chat=solve-save]').click()
                # Save and replay are separate decisions. The second target must
                # not be exposed under a second click at the save coordinates.
                if not before:
                    replay=page.locator('.solve-replay')
                    title=replay.locator(':scope > summary')
                    title.wait_for()
                    assert len(commands)==1 and commands[0]['action']=='save'
                    assert not replay.evaluate('el=>el.open')
                    assert page.locator('[data-chat=solve-repeat]').is_hidden()
                    title.press('Enter')
                    assert replay.evaluate('el=>el.open')
                page.locator('[data-chat=solve-repeat]').wait_for()
                assert len(commands)==1
                snap('.solve-replay' if not before else '[data-chat=solve-files]','03-replay')
                if not before:
                    assert commands[0]['outputs']==['stage5'] and commands[0]['parameter_labels']=={'stage2.task':'Формат'}
                    start=page.locator('[data-chat=solve-repeat]')
                    assert start.is_disabled()
                    value=page.locator('[data-solve-input]').first
                    value.fill('Кратко')
                    with page.expect_file_chooser() as chooser:page.locator('[data-chat=solve-files]').click()
                    chooser.value.set_files({'name':'next.txt','mimeType':'text/plain','buffer':b'Next meeting'})
                    page.wait_for_function('''()=>document.querySelector('[data-chat=solve-repeat]')?.disabled===false''')
                    assert value.input_value()=='Кратко'
                    assert 'next.txt' in page.locator('.flow-slot').first.inner_text()
                    selected=page.locator('.flow-slot [data-chat-remove-media]').get_attribute('data-chat-remove-media')
                    assert selected and selected.startswith('media:') and len(commands)==1
                    start.click()
                    page.locator('[data-tone=active]').first.wait_for()
                    assert len(commands)==2 and commands[-1]['action']=='repeat'
                    assert commands[-1]['process_version']==2 and 'files' not in commands[-1]
                    assert commands[-1]['file_inputs']=={'file1':selected}
                    assert commands[-1]['parameters']=={'format':'Кратко'}
                    assert page.locator('[data-tone=complete]').count()==2 and page.locator('[data-tone=future]').count()==2
                    snap('.flow-timeline','04-running')
                    assert page.locator('[aria-current=step] .flow-step-text').inner_text().startswith(titles[2])
                    tones=page.locator('.flow-list>li').evaluate_all('els=>els.map(el=>[el.dataset.tone,getComputedStyle(el).backgroundColor,el.getBoundingClientRect().width])')
                    report['tones']=tones
                    assert [x[0] for x in tones]==['complete','complete','active','future','future']
                    assert len(set(x[1] for x in tones))==3
                    assert all(v['sw']<=v['w']+1 for v in report.values() if isinstance(v,dict) and 'sw' in v)
                    jump=page.locator('[data-chat=solve-jump]')
                    assert '3 / 5' in jump.inner_text()
                    jump.click()
                    assert page.locator('[aria-current=step] .flow-head').evaluate('el=>el===document.activeElement')
                    assert not page.locator('[aria-current=step] details').first.evaluate('el=>el.open')
                    assert page.locator('[data-chat=solve-cancel]').is_enabled()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                assert not report['errors'] and not report['posts']
                report.update(stage='complete',actions=[x['action'] for x in commands])
            finally:browser.close()
    finally:
        done.set();server.join(8)
        report['stopped']=not server.is_alive()
        (out/('flow-'+str(width)+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2))
        assert report['stopped']
