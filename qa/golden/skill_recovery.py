"""Targeted WebKit regression. Installed Personal, real HTTP, dispatcher boundary."""
import asyncio
from contextlib import closing, contextmanager
from multiprocessing import get_context
import os
import socket
import sqlite3

import pytest
from playwright.sync_api import sync_playwright, expect

from spl.personal.validation import new_id


def serve_profile(root, ids, lang, pipe):
    from hypercorn.asyncio import serve
    from hypercorn.config import Config
    from spl.personal.local_service import LocalService
    from spl.personal.control import create_local_app
    from spl.personal.local_auth import LocalAuth
    from spl.personal.interface_languages import languages
    from tests.personal.test_agents import publish, approve
    from tests.personal.test_skills import bind
    os.environ.update(SPL_PERSONAL_HOST_ROOT=str(root/"host"),SPL_MANUAL_SKILLS="1")
    first = not (root/"P"/"personal.sqlite3").exists()
    with closing(LocalService(root/"P", ids, reserve_bytes=0)) as service:
        if first:
            service.experience.setup(dict(step=5, action="finish"))
            languages(service.store,dict(select=lang))
            agent = approve(service,publish(service))
            folder = root/"verify"
            folder.mkdir()
            (folder/"SKILL.md").write_text("---\nname: verify\ndescription: Review units\n---\nCheck units.")
            bind(service.agents,agent,folder)
        else:
            agent = service.agents.list()[0]
        def dispatched(entity):
            with (root/"dispatch").open("a") as f:
                print(entity,file=f)
        service.agents._launch = dispatched
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            addr = "127.0.0.1:"+str(sock.getsockname()[1])
        url = "http://"+addr
        auth = LocalAuth(ids[0],new_id(),url)
        cfg = Config()
        cfg.bind, cfg.errorlog, cfg.accesslog = [addr], None, None
        app = create_local_app(service,auth)
        async def wait():
            pipe.send((url,dict(ticket=auth.issue_ticket(),installation_id=auth.installation,
                                generation=auth.generation),agent["id"]))
            while not pipe.poll():
                await asyncio.sleep(.05)
        asyncio.run(serve(app,cfg,shutdown_trigger=wait))


@contextmanager
def opened(root, ids, lang="ru", width=375):
    ctx = get_context("spawn")
    parent, other = ctx.Pipe()
    child = ctx.Process(target=serve_profile,args=(root,ids,lang,other))
    child.start()
    try:
        assert parent.poll(12)
        url, login, agent = parent.recv()
        with sync_playwright() as pw,pw.webkit.launch() as browser:
            theme = "dark" if width==1440 else "light"
            context = browser.new_context(viewport={"width":width,"height":900 if width==1440 else 812},
                                          color_scheme=theme,has_touch=width==375)
            client = context.request
            assert client.post(url+"/personal/v1/bootstrap/launcher",headers={"Origin":url},data=login).ok
            page = context.new_page()
            page.set_default_timeout(6500)
            page.goto(url+"/")
            page.locator("html[lang^="+lang+"] h1").first.wait_for()
            page.evaluate("t=>document.documentElement.dataset.theme=t",theme)
            page.evaluate("a=>location.hash='agent/'+a",agent)
            page.locator("[id^=skill-prompt-]").first.wait_for()
            yield page, agent
            context.close()
    finally:
        parent.send(True)
        child.join(6)
        if child.is_alive():
            child.terminate()
            child.join()
        assert child.exitcode == 0


def runs(root, count):
    with closing(sqlite3.connect(root/"P"/"personal.sqlite3")) as db:
        ids = {r[0] for r in db.execute("SELECT id FROM agent_runs")}
        links = {r[0] for r in db.execute("SELECT run FROM skill_intents WHERE run IS NOT NULL")}
        calls = (root/"dispatch").read_text().splitlines() if (root/"dispatch").exists() else []
        assert ids == links == set(calls) and len(ids) == len(calls) == count
        return calls


def test_protocol(tmp_path):
    root = tmp_path.resolve()
    ids = tuple(new_id() for _ in range(3))
    with opened(root, ids) as (p,agent):
        api = p.url.split("/#")[0]+"/personal/v1"
        session = p.request.get(api+"/session").json()["data"]
        headers = {"Origin":api.split("/personal")[0],"X-CSRF-Token":session["csrf"],"X-SPL-Generation":session["generation"]}
        row = p.request.get(api+"/skills").json()["data"]["items"][0]
        ref = dict(id=row["id"],revision=row["bindings"][0]["revision"],fingerprint=row["fingerprint"])
        data = dict(operation_id=new_id(),agent_id=agent,selection=ref,prompt="Review units")
        prepare = dict(data,version=1,expected=0,action="prepare")
        def post(path,body,h=headers):
            return p.request.post(api+"/skills/"+path,headers=h,data=body)
        assert post("intents",prepare,{**headers,"X-Splime-Source":"hub"}).status == 403
        assert post("intents",prepare).ok
        assert post("intents",prepare).json()["data"]["state"] == "prepared"
        url=api+"/skills/intents/"+data["operation_id"]
        assert p.request.get(url,headers={**headers,"X-Splime-Source":"sdk"}).status == 403
        assert p.request.get(url,headers=headers).json()["data"]["state"] == "prepared"
        proof=dict(agent=agent,skill=ref["id"],revision=ref["revision"],fingerprint=ref["fingerprint"],generation=1)
        assert p.request.get(url+"/slot",params=proof,headers={**headers,"X-Splime-Source":"sdk"}).status==403
        assert p.request.get(url+"/slot",params=proof,headers=headers).json()["data"]["state"]=="prepared"
        assert p.request.get(url+"/slot",params=dict(proof,generation=2),headers=headers).status==409
        external=p.request.get(api+"/skills",headers={**headers,"X-Splime-Source":"sdk"}).json()["data"]
        assert "intents" not in external and "intent_version" not in external
        assert post("runs",data).status == 409
        start = dict(data,intent=dict(version=1,generation=1))
        for token in (None,{},{"version":True,"generation":1},{"version":2,"generation":1}):
            assert 400 <= post("runs",dict(start,intent=token)).status < 500
        runs(root,0)
        assert post("runs",start).ok
        run = runs(root,1)[0]
    with opened(root,ids) as (p,agent):
        api = p.url.split("/#")[0]+"/personal/v1"
        session = p.request.get(api+"/session").json()["data"]
        headers = {"Origin":api.split("/personal")[0],"X-CSRF-Token":session["csrf"],"X-SPL-Generation":session["generation"]}
        assert post("runs",start,headers).json()["data"]["id"] == run
        assert post("runs",dict(start,prompt="Different"),headers).status == 409
        runs(root,1)


def visible(p, button):
    p.wait_for_timeout(370)
    geom = button.evaluate("""b=>{let r=b.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
        return [innerWidth,Math.round(y),b.contains(document.elementFromPoint(x,y)),
                document.documentElement.scrollWidth-innerWidth,b===document.activeElement]}""")
    print("recovery viewport, y, center, overflow, focus",geom)
    assert geom[2] and not geom[3]


@pytest.mark.parametrize("lost,lang,width", [
    ("accepted","en",375), ("before","ru",375), ("prepare","en",1440), ("accepted","ru",1440)])
def test_recovery(tmp_path, lost, lang, width):
    root = tmp_path.resolve()
    ids = tuple(new_id() for _ in range(3))
    text = "Inspect the units"
    actions = []
    def btn(key):
        return p.locator("[data-agent-action=skill-"+key+"]").first
    def press(button):
        button.focus()
        button.press("Enter")
    def intercept(r):
        body = r.request.post_data_json
        event = body.get("action","start")
        actions.append((event,body["operation_id"]))
        if lost=="before" and event=="start":
            r.abort("failed")
            return
        response = r.fetch()
        assert response.status==200
        if (event=="prepare" and lost=="prepare") or (event=="start" and lost=="accepted"):
            r.abort("failed")
        else:
            r.fulfill(response=response)
    count = int(lost=="accepted")
    with opened(root,ids,lang,width) as (p,agent):
        p.route("**/skills/*",intercept)
        field = p.locator("[id^=skill-prompt-]").first
        field.fill(text)
        btn("run").tap() if width==375 else press(btn("run"))
        expect(btn("new")).to_be_enabled()
        visible(p,btn("run"))
        field.fill("second draft")
        press(btn("new"))
        expect(p.get_by_role("dialog")).to_be_visible()
        p.keyboard.press("Escape")
        expect(btn("new")).to_be_focused()
        expect(field).to_have_value("second draft")
        assert [a[0] for a in actions] == (["prepare"] if lost=="prepare" else ["prepare","start"])
        runs(root,count)
    with opened(root,ids,lang,width) as (p,agent):
        posts = []
        p.on("request",lambda r: posts.append(r.post_data_json) if "/skills/" in r.url and r.method=="POST" else None)
        p.reload()
        field = p.locator("[id^=skill-prompt-]").first
        expect(field).to_have_value("")
        visible(p,btn("run"))
        if os.environ.get("SPL_VISUAL_DIR") and lost=="accepted":
            p.screenshot(path=os.path.join(os.environ["SPL_VISUAL_DIR"],"skill-"+str(width)+".png"))
        assert not posts
        field.fill(text)
        press(btn("run"))
        p.wait_for_url("**/#agent-run/*")
        run = runs(root,1)[0]
        assert run in p.url
        p.wait_for_function("()=>document.querySelector('[data-render-key^=agent-run-]')")
        p.wait_for_timeout(350)
        assert any(v.get("action")=="seen" for v in posts)
        assert len([v for v in posts if "intent" in v])==1-count
        assert all(v["operation_id"]==actions[0][1] for v in posts)
        p.evaluate("a=>location.hash='agent/'+a",agent)
        field.wait_for()
        expect(btn("new")).to_have_count(0)
        field.fill(text)
        press(btn("run"))
        p.wait_for_url("**/#agent-run/*")
        assert runs(root,2)[1] in p.url and run not in p.url
        print("one recovered, explicit second run",lost,lang,width)


def test_two_tabs(tmp_path):
    root = tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3))) as (first,agent):
        other = first.context.new_page()
        other.set_default_timeout(6000)
        other.goto(first.url)
        held = []
        posts = []
        for page in (first,other):
            page.locator("[id^=skill-prompt-]").first.fill("one operation")
            page.on("request",lambda req:posts.append(req) if req.url.endswith("/skills/runs") else None)
        def pause(route):
            response = route.fetch()
            assert response.status==200
            held.append((route,response))
        first.route("**/skills/intents",pause)
        def btn(page, name):
            return page.locator("[data-agent-action=skill-"+name+"]").first
        btn(first,"run").click()
        for _ in range(60):
            first.wait_for_timeout(60)
            if held:
                break
        assert held
        btn(other,"run").click()
        expect(btn(other,"close")).to_be_enabled()
        btn(other,"close").click()
        expect(btn(other,"close")).to_have_count(0)
        held[0][0].fulfill(response=held[0][1])
        expect(btn(first,"run")).to_be_enabled()
        runs(root,0)
        assert len(posts)==1
        btn(other,"run").click()
        other.wait_for_url("**/#agent-run/*")
        runs(root,1)


def test_read_failed(tmp_path):
    with opened(tmp_path.resolve(),tuple(new_id() for _ in range(3))) as (p,agent):
        def disconnected(route):
            route.abort("failed")
        p.route("**/skills",disconnected)
        p.reload()
        check = p.locator("[data-agent-action=skill-check]").first
        expect(check).to_be_visible()
        expect(p.locator("[data-agent-action=skill-run]")).to_have_count(0)
        p.unroute("**/skills",disconnected)
        check.click()
        expect(p.locator("[id^=skill-prompt-]").first).to_be_visible()
        runs(tmp_path.resolve(),0)


@pytest.mark.parametrize("case",["legacy","wrong_echo","wrong_generation","wrong_selection","logout"])
def test_only_agreed(case,tmp_path):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3))) as (p,agent):
        commands=[]
        def route(r):
            endpoint=r.request.url.rsplit('/',1)[-1]
            if r.request.method=='POST':
                commands.append(endpoint)
            response=r.fetch()
            envelope=response.json()
            if case=='legacy' and endpoint=='skills':
                for key in ('intents','intent_version'):
                    del envelope['data'][key]
            if endpoint=='intents' and r.request.post_data_json['action']=='prepare':
                if case=='wrong_echo':envelope['data']['operation_id']=new_id()
                if case=='wrong_generation':envelope['data']['generation']+=1
                if case=='wrong_selection':envelope['data']['selection']['revision']+=1
                if case=='logout':
                    return r.fulfill(response=response,status=401,json={**envelope,'error':{'code':'unauthorized'}})
            r.fulfill(response=response,json=envelope)
        p.route("**/skills",route)
        p.route("**/skills/*",route)
        p.reload()
        if case=='legacy':
            expect(p.locator("[role=alert]").first).to_be_visible()
            expect(p.locator("[data-agent-action=skill-run]:enabled")).to_have_count(0)
            assert not commands
        else:
            field=p.locator("[id^=skill-prompt-]").first
            field.fill("Non-sensitive canopy")
            p.locator("[data-agent-action=skill-run]").first.click()
            p.wait_for_timeout(850)
            print(case,commands)
            if case=='logout':
                expect(field).to_have_count(0)
                assert 'Non-sensitive canopy' not in p.locator('body').inner_text()
            assert commands==["intents"]
        runs(root,0)


def test_previous_generation_after_lost_reply(tmp_path):
    root = tmp_path.resolve()
    with opened(root, tuple(new_id() for _ in range(3))) as (p,agent):
        api = p.url.split("/#")[0]+"/personal/v1"
        session = p.request.get(api+"/session").json()["data"]
        headers = {"Origin":api.split("/personal")[0],"X-CSRF-Token":session["csrf"],"X-SPL-Generation":session["generation"]}
        def submit(body):
            response=p.request.post(api+"/skills/intents",headers=headers,data=body)
            assert response.ok
            return response.json()["data"]
        def btn(key):
            return p.locator("[data-agent-action=skill-"+key+"]").first
        def lose(route):
            assert route.fetch().ok
            route.abort("failed")
        p.route("**/skills/intents",lose,times=1)
        field = p.locator("[id^=skill-prompt-]").first
        field.fill("earlier draft")
        btn("run").click()
        expect(btn("check")).to_be_enabled()
        text="  revision B\n\tretain  "
        field.fill(text)
        old=p.request.get(api+"/skills").json()["data"]["intents"][0]
        assert old["state"]=="prepared"
        submit(dict(action="close",operation_id=old["operation_id"],generation=1,version=1))
        other=submit(dict(action="prepare",version=1,expected=1,selection=old["selection"],
            operation_id=new_id(),agent_id=agent,prompt="unrelated tab"))
        with p.expect_response(api+"/skills/intents/"+old["operation_id"]) as checked:
            btn("check").click()
        assert checked.value.json()["data"]["state"]=="closed"
        status=p.locator("[data-skill-recovery]")
        expect(status).to_have_attribute("data-operation",other["operation_id"])
        assert "earlier draft" not in status.inner_text() and "unrelated tab" not in status.inner_text()
        expect(field).to_have_value(text)
        btn("close").click()
        expect(status).to_have_count(0)
        expect(field).to_have_value(text)
        runs(root,0)


@pytest.mark.parametrize("width,lang,caption",[(375,"ru","Открыть прошлый запуск"),(1440,"en","Open previous run")])
def test_open_confirmed_in_original_tab(tmp_path,width,lang,caption):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3)),lang,width) as (p,agent):
        def btn(action):
            return p.locator("[data-agent-action=skill-"+action+"]").first
        observed=[]
        def observe(req):
            if "/skills/" in req.url and req.method=="POST":
                observed.append(req.post_data_json.get("action","runs"))
        p.on("request",observe)
        def lost(r):
            assert r.fetch().ok
            r.abort("failed")
        p.route("**/skills/runs",lost,times=1)
        prompt=p.locator("[id^=skill-prompt-]").first
        prompt.fill("Count the invoices")
        btn("run").click()
        expect(btn("new")).to_be_enabled()
        updated="  Preserve this edit\nwith its spacing.  "
        prompt.fill(updated)
        with p.expect_response(lambda r:r.request.method=="GET" and r.url.endswith("/skills")) as status:
            btn("check").click()
        entry=status.value.json()["data"]["intents"][0]
        assert entry["state"]=="accepted" and entry["run_id"]==runs(root,1)[0]
        notice=p.locator("[data-skill-recovery]")
        expect(notice).to_contain_text("принял" if lang=="ru" else "accepted")
        expect(prompt).to_have_value(updated)
        label=btn("run").inner_text()
        assert observed==["prepare","runs"]
        btn("run").click()
        p.wait_for_url("**/#agent-run/*")
        assert p.url.endswith(entry["run_id"])
        for i in range(60):
            p.wait_for_timeout(60)
            if "seen" in observed:break
        print(width,lang,label,observed,"dispatch",len(runs(root,1)))
        assert observed==["prepare","runs","seen"] and label==caption
        p.evaluate("id=>location.hash='agent/'+id",agent)
        expect(prompt).to_have_value(updated)
        expect(notice).to_have_count(0)


@pytest.mark.parametrize("action",["open","run"])
def test_incidental_refresh_preserves_distinct_recovery_actions(tmp_path,action):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3))) as (p,agent):
        def button(name):
            return p.locator("[data-agent-action=skill-"+name+"]").first
        def lose_response(r):
            assert r.fetch().ok
            r.abort("failed")
        sent=[]
        p.on("request",lambda r: sent.append(r.post_data_json) if r.url.endswith("/skills/runs") else None)
        p.route("**/skills/runs",lose_response,times=1)
        field=p.locator("[id^=skill-prompt-]").first
        first="  Check the table\nwith the original conditions."
        field.fill(first)
        button("run").click()
        expect(button("new")).to_be_enabled()
        revised="Check a different table"
        field.fill(revised)
        button("review").click()
        expect(p.locator("#skill-review")).to_be_visible()
        expect(button("open")).to_have_text("Открыть прошлый запуск")
        expect(button("run")).to_contain_text("Повторить")
        expect(field).to_have_value(revised)
        assert len(sent)==1 and sent[0]["prompt"]==first
        with p.expect_response(lambda r:r.url.endswith("/skills/intents") and r.request.post_data_json.get("action")=="seen") as seen:
            button(action).click()
        assert seen.value.ok and seen.value.request.post_data_json["operation_id"]==sent[0]["operation_id"]
        p.wait_for_url("**/#agent-run/*")
        assert p.url.endswith(runs(root,1)[0])
        assert sent==[sent[0]]*(1 if action=="open" else 2)
        p.evaluate("id=>location.hash='agent/'+id",agent)
        expect(field).to_have_value(revised)
        expect(p.locator("[data-skill-recovery]")).to_have_count(0)
        print(action,"requests",len(sent),"runs",len(runs(root,1)))


@pytest.mark.parametrize('width,lang',[(375,'ru'),(1440,'en')])
@pytest.mark.parametrize('completed',[0,1,2])
def test_preparation_slot_after_two_tabs(tmp_path,width,lang,completed):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3)),lang,width) as (p,agent):
        def btn(tab,k):
            return tab.locator('[data-agent-action=skill-'+k+']').first
        def field(tab):
            return tab.locator('[id^=skill-prompt-]').first
        delivery=[]
        p.on("request",lambda r:delivery.append(r.post_data_json) if r.url.endswith(("/skills/intents","/skills/runs")) else None)
        p.route("**/skills/intents",lambda r:r.abort("failed"),times=1)
        original="\n\t First draft  \n"
        updated="\n\t My revision  \n"
        field(p).fill(original)
        btn(p,'run').click()
        expect(btn(p,'check')).to_be_enabled()
        field(p).fill(updated)
        b=p.context.new_page()
        b.goto(p.url)
        for i in range(completed):
            if i:b.evaluate("id=>location.hash='agent/'+id",agent)
            field(b).fill("Other request "+str(i))
            with b.expect_response(lambda r:r.url.endswith("/skills/intents") and r.request.post_data_json["action"]=="seen") as viewed:
                btn(b,'run').click()
            assert viewed.value.ok
        b.close()
        p.bring_to_front()
        if completed==2:
            p.route("**/skills/intents/*",lambda r:r.abort("failed"),times=1)
            with p.expect_event("requestfailed",predicate=lambda r:"/skills/intents/" in r.url):
                btn(p,'check').click()
            expect(p.locator('[data-skill-recovery] [role=alert]')).to_be_visible()
            expect(field(p)).to_have_value(updated)
            expect(p.locator('[data-skill-recovery] pre')).to_have_text(original,use_inner_text=False)
            assert not btn(p,'run').is_visible() or btn(p,'run').is_disabled()
        with p.expect_response(lambda r:r.url.endswith("/skills") and r.request.method=="GET"):
            btn(p,'check').click()
        if completed:
            expect(p.locator('[data-skill-displaced]')).to_be_visible()
        source=p.locator('[data-skill-displaced] pre' if completed else '[data-skill-recovery] pre')
        expect(source).to_be_visible()
        assert source.text_content()==original
        expect(field(p)).to_have_value(updated)
        assert len(delivery)==1
        runs(root,completed)
        with p.expect_response(lambda r:r.url.endswith("/skills/intents") and r.request.post_data_json["action"]=="seen") as seen:
            btn(p,'run').click()
        assert seen.value.ok
        p.wait_for_url("**/#agent-run/*")
        assert p.url.endswith(runs(root,completed+1)[-1])
        assert len(delivery)==4
        lost,prepared,run,ack=delivery
        assert prepared['expected']==completed and ack['generation']==completed+1
        assert prepared['operation_id']==run['operation_id']==ack['operation_id']
        assert (prepared==lost)==(not completed)
        assert (prepared['operation_id']==lost['operation_id'])==(not completed)
        assert prepared['prompt']==run['prompt']==(updated if completed else original)
        p.evaluate("id=>location.hash='agent/'+id",agent)
        expect(field(p)).to_have_value('' if completed else updated)
        print(width,'other generations',completed,'launches',len(runs(root,completed+1)))
