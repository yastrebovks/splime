"""Reusable checks on the installed Console. No access to private browser state."""
from playwright.sync_api import expect


def activate(p,el):
    expect(el).to_be_enabled()
    if p.viewport_size['width']==375:el.tap()
    else:el.click()


def command(p,store,chat,press,action):
    with p.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/'+chat['id']+'/task')) as result:
        press()
    response=result.value
    assert response.ok,(action,response.status)
    body=response.request.post_data_json
    assert body['action']==action
    after=store.chats.get(chat['id'])
    assert not after['active']
    print(action,body.get('navigation'),body.get('offset'),response.status,after['task']['phase'])
    p.wait_for_timeout(340)
    return body,after


def choose_visible(p,store,chat,first,entity):
    expect(first).to_be_visible()
    assert 'primary' in first.get_attribute('class').split()
    body,after=command(p,store,chat,lambda:activate(p,first),'use')
    assert after['task']['phase']=='ready'
    saved=after['task']['choices']['check']
    assert saved['entity']==entity and saved['key']==body['key']


def page_sequence(p,store,chat,node,target,inspect):
    def nav(where):
        return node.locator('[data-chat=solve-page][data-key='+where+']')
    def apply(press):
        body,after=command(p,store,chat,press,'browse')
        return body,after['task']['searches']['check']
    first=chat['task']['searches']['check']
    expect(nav('next')).to_be_visible()
    assert not node.locator('details.choice-search').evaluate('el=>el.open')
    body,page=apply(lambda:activate(p,nav('next')))
    assert 'query' not in body and body['proof']==first['proof'] and 'query' not in page
    assert (page['count'],page['offset'],len(page['items']))==(9,8,1)
    assert len({x['key'] for x in first['items']+page['items']})==9
    activate(p,node.locator('details.choice-search summary'))
    field=node.locator('#solve-query')
    field.fill(target)
    expect(nav('previous')).to_be_hidden()
    reset=node.locator('[data-chat=solve-reset-query]')
    expect(reset).to_be_visible()
    inspect(field,reset)
    field.press('Escape')
    expect(field).to_have_value('')
    expect(field).to_be_focused()
    _,back=apply(lambda:activate(p,nav('previous')))
    assert back['items']==first['items'] and back['proof']==first['proof']
    _,last=apply(lambda:activate(p,nav('next')))
    assert last['offset']==8
    if not field.is_visible():activate(p,node.locator('details.choice-search summary'))
    field.fill(target)
    body,hit=apply(lambda:field.press('Enter'))
    assert body['query']==target and body['offset']==hit['offset']==0 and hit['count']==1
    assert hit['items'][0]['name']==target
    field.fill('')
    body,all_items=apply(lambda:activate(p,node.locator('[data-chat=solve-browse]')))
    assert body['query']==all_items['query']=='' and all_items['offset']==0
    _,again=apply(lambda:activate(p,nav('auto')))
    assert 'query' not in again and again['items']==first['items']


def interleaved_search(p,store,chat,node):
    """A stale tab and a delayed acknowledgement cannot commit another choice."""
    stale=p.context.new_page()
    stale.set_default_timeout(6000)
    stale.goto(p.url)
    old=stale.locator('[data-chat=solve-use]').first
    expect(old).to_be_visible()
    p.bring_to_front()
    activate(p,node.locator('details.choice-search summary'))
    field=node.locator('#solve-query')
    field.fill('продажи')
    pending=[]
    def hold(route):
        response=route.fetch()
        assert response.ok and route.request.post_data_json['query']=='продажи'
        pending.append((route,response))
    p.route('**/chats/'+chat['id']+'/task',hold,times=1)
    field.press('Enter')
    for i in range(100):
        if pending:break
        p.wait_for_timeout(50)
    assert pending
    field.fill('возвраты')
    route,response=pending.pop()
    with p.expect_response(lambda r:r.url.endswith('/'+chat['id']+'/task')):
        route.fulfill(response=response)
    expect(field).to_have_value('возвраты')
    expect(node.locator('[data-chat=solve-reset-query]')).to_be_visible()
    def saved():
        row=store.chats.get(chat['id'])
        assert not row['active'] and not row['task']['choices']
        return row['task']['searches']['check']['query']
    assert saved()=='продажи'
    stale.bring_to_front()
    with stale.expect_response(lambda r:r.url.endswith('/'+chat['id']+'/task')) as result:
        activate(stale,old)
    assert result.value.status==409 and result.value.request.post_data_json['action']=='use'
    expect(stale.locator('#solve-query')).to_have_value('продажи')
    assert saved()=='продажи'
    stale.close()
    p.bring_to_front()
    expect(field).to_have_value('возвраты')
    _,row=command(p,store,chat,lambda:field.press('Enter'),'browse')
    assert row['task']['searches']['check']['query']==saved()=='возвраты'
    print('held search, stale use rejected, later edit applied')
