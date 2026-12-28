"""WebKit checks at the command boundary, using the local owner API."""
from skill_recovery import opened, runs, expect, new_id, pytest


@pytest.mark.parametrize('interruption',['dialog','close','seen'])
def test_release_must_be_current(tmp_path,interruption):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3)),'en',1440) as (p,agent):
        def btn(action):
            return p.locator('[data-agent-action=skill-'+action+']').first
        field=p.locator('[id^=skill-prompt-]').first
        writes=[]
        p.on('request',lambda r:writes.append(r.post_data_json) if r.url.endswith(('/skills/intents','/skills/runs')) else None)
        def lost(route):
            assert route.fetch().ok
            route.abort('failed')
        field.fill('original')
        pattern='**/skills/intents'
        if interruption=='seen':
            p.route(pattern,lambda r:r.abort('failed') if r.request.post_data_json['action']=='seen' else r.continue_())
            with p.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/intents')):
                btn('run').click()
            run=runs(root,1)[0]
            p.unroute(pattern)
            p.evaluate("a=>location.hash='agent/'+a",agent)
            expect(btn('run')).to_have_text('Open previous run')
            with p.expect_response(lambda r:r.url.endswith('/skills/intents') and r.request.post_data_json['action']=='seen') as ack:
                btn('run').click()
            assert ack.value.ok and p.url.endswith(run)
            assert [x.get('action','run') for x in writes]==['prepare','run','seen','seen']
            runs(root,1)
            return
        p.route(pattern,lost,times=1)
        with p.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/intents')):
            btn('run').click()
        field.fill('second')
        btn('check').click()
        expect(btn('close')).to_be_enabled()
        if interruption=='close':
            p.route(pattern,lost,times=1)
            with p.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/intents')):
                btn('close').click()
            btn('check').click()
            assert [r['action'] for r in writes]==['prepare','close']
        else:
            btn('new').click()
            dialog=p.get_by_role('dialog')
            expect(dialog).to_be_visible()
            api=p.url.split('/#')[0]+'/personal/v1'
            session=p.request.get(api+'/session').json()['data']
            headers={'Origin':api.split('/personal')[0],'X-CSRF-Token':session['csrf'],'X-SPL-Generation':session['generation']}
            close=dict(action='close',operation_id=writes[0]['operation_id'],version=1,generation=1)
            assert p.request.post(api+'/skills/intents',headers=headers,data=close).ok
            dialog.locator('[data-decision=yes]').click()
            expect(p.locator('[role=alert]').first).to_be_visible()
            assert len(writes)==1
        expect(btn('close')).to_have_count(0)
        expect(field).to_have_value('second')
        runs(root,0)
        with p.expect_response(lambda r:r.url.endswith('/skills/intents') and r.request.post_data_json['action']=='seen') as ack:
            btn('run').click()
        assert ack.value.ok
        assert writes[-2]['prompt']=='second' and writes[-3]['expected']==1
        runs(root,1)


@pytest.mark.parametrize('race',[False,True])
def test_direct_after_reload(tmp_path,race):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3)),'en',375) as (p,agent):
        field=p.locator('[id^=skill-prompt-]').first
        def btn(action):
            return p.locator('[data-agent-action=skill-'+action+']').first
        def drop(route):
            assert route.fetch().ok
            route.abort('failed')
        def posts(page,writes):
            page.on('request',lambda r:writes.append(r.post_data_json) if
                    r.method=='POST' and r.url.endswith(('/skills/intents','/skills/runs')) else None)
        first=[]
        posts(p,first)
        p.route('**/skills/runs',drop,times=1)
        field.fill('one')
        with p.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/runs')):
            btn('run').tap()
        a=runs(root,1)[0]
        p.reload()
        expect(field).to_have_value('')
        expect(btn('run')).to_have_text('Open previous run')
        expect(btn('new')).to_be_disabled()
        field.fill('two\nmore' if race else 'one')
        expect(btn('new')).to_be_enabled()
        btn('new').tap()
        dialog=p.get_by_role('dialog')
        expect(dialog).to_be_visible()
        p.keyboard.press('Escape')
        expect(btn('new')).to_be_focused()
        assert len(first)==2 and runs(root,1)==[a]
        btn('new').tap()
        expect(dialog).to_be_visible()
        yes=dialog.locator('[data-decision=yes]')
        if race:
            second=p.context.new_page()
            second.goto(p.url)
            other=[]
            posts(second,other)
            other_field=second.locator('[id^=skill-prompt-]').first
            other_field.fill('other')
            second.locator('[data-agent-action=skill-new]').first.tap()
            second.route('**/skills/intents',lambda r:drop(r) if r.request.post_data_json['action']=='prepare' else r.continue_())
            with second.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/intents')):
                second.locator('[data-decision=yes]').tap()
            assert [b['action'] for b in other]==['seen','prepare'] and other[-1]['expected']==1
            yes.tap()
            expect(p.locator('[role=alert]').first).to_be_visible()
            expect(field).to_have_value('two\nmore')
            assert len(first)==2 and runs(root,1)==[a]
            second.close()
            return
        p.route('**/skills/runs',drop,times=1)
        with p.expect_event('requestfailed',predicate=lambda r:r.url.endswith('/skills/runs')):
            yes.tap()
        b=runs(root,2)[1]
        assert b!=a and [r.get('action','run') for r in first]==['prepare','run','seen','prepare','run']
        assert first[0]['operation_id']==first[1]['operation_id']==first[2]['operation_id']
        assert first[0]['operation_id']!=first[3]['operation_id']==first[4]['operation_id']
        assert first[3]['expected']==1 and first[4]['intent']['generation']==2
        assert first[4]['prompt']==first[1]['prompt']=='one'
        p.reload()
        expect(btn('run')).to_have_text('Open previous run')
        btn('run').tap()
        expect(p).to_have_url(p.url.split('/#')[0]+'/#agent-run/'+b)
        assert runs(root,2)==[a,b]
