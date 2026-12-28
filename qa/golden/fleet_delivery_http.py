"""Local HTTP regression for private delivery, including an explicit guest grant."""
from contextlib import closing, ExitStack
from pathlib import Path
import sys
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from spl.fleet import FleetError
from spl.personal import fleet_inference as fi_receiver
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id
from spl.personal.fleet_inference import Receiver

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'spl-server'/'tests'))
from test_inference import fleet, link


@pytest.mark.parametrize("body,visible",[
    ("\u200b",False), ("\u2060\u034f",False), ("\u2800",False), ("\u3164",False),
    ("  \t",False), ("\u200bЖ\u200b",True), ("👩🏽‍💻",True),
    ("\n"*8191+"^",True), ("\n"*8191+"🤝🏽",True), (" \x60  ",True), ("🏾",False),
    (" "*8192+"да",True), ("X"*262144,True), ("X"*262145,None)],
    ids="hidden invisible braille filler space mixed zwj edge multibyte accent modifier indent limit overflow".split())
def test_delivery(fleet,tmp_path,monkeypatch,body,visible):
    (x,y),_,payer,req,data = fleet
    x.sharing=y.sharing=True
    mp=monkeypatch
    with ExitStack() as cleanup:
        def personal(name):
            return cleanup.enter_context(closing(LocalService(tmp_path/name,tuple(new_id() for _ in range(3)),reserve_bytes=0)))
        s,target=personal("a"),personal("b")
        code=x.store.issue_fleet_enrollment("user2","origin",s.store.installation_id,x.until(120))
        origin=x.store.redeem_fleet_enrollment(code["enrollment_code"],s.store.installation_id)["credential"]
        user=x.store.create_token(owner_id="user2",subject_type="user",subject_id="user2")["token"]
        pause=.002
        code=x.store.issue_fleet_enrollment('user1','actual-b',target.store.installation_id,x.until(90))
        device=x.store.redeem_fleet_enrollment(code['enrollment_code'],target.store.installation_id)
        from daemon_server.app import create_app
        import socket,asyncio,time
        from threading import Thread
        from hypercorn.asyncio import serve
        from hypercorn.config import Config
        from spl.fleet.transport110 import FleetTransport
        from spl.fleet import fingerprint
        from spl.personal.fleet_chat import FleetChat
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            addr='127.0.0.1:'+str(sock.getsockname()[1])
        url='http://'+addr
        x.authority=fingerprint(url)
        app=create_app(x.store)
        app.extensions['fleet_inference']=x
        from quart import request as http_request
        @app.after_request
        async def delayed_response(resp):
            if http_request.path.split('/')[-1] in ('go','start'):
                print("HTTP",http_request.path.split('/')[-1],resp.status_code,"response delay",pause)
                await asyncio.sleep(pause)
            return resp
        stopped=Event()
        async def shutdown():
            while not stopped.is_set():await asyncio.sleep(.03)
        cfg=Config();cfg.bind=[addr];cfg.errorlog=None;cfg.accesslog=None
        thread=Thread(target=lambda:asyncio.run(serve(app,cfg,shutdown_trigger=shutdown)),daemon=True)
        thread.start()
        def done():
            stopped.set();thread.join(4)
            assert not thread.is_alive()
        cleanup.callback(done)
        time.sleep(.32)
        s.fleet_chat=FleetChat(s,FleetTransport(url,origin),user)
        transport=FleetTransport(url,device['credential'])
        token=x.store.create_token(owner_id='user1',subject_type='user',subject_id='user1')['token']
        receiver=Receiver(target,transport,token)
        executions=[]
        def chat(payload,**kw):
            kw['guard']()
            result=dict(id='local',request_end_confirmed=True,state='succeeded',usage_confirmed=True,input_tokens=6,output_tokens=1019)
            kw['on_accepted'](result)
            executions.append('local')
            kw['_fleet_output'](body)
            return result
        runtime=SimpleNamespace(chat=chat,stopping=Event(),generations={},slots=[],request_lock=Lock(),loaded=dict(context_tokens=4096))
        mp.setattr(target.local_ai,'runtime_for',lambda profile:runtime)
        mp.setattr(fi_receiver,'pin',lambda r,p:req['model'])
        mp.setattr('spl.personal.local_ai.count_prompt',lambda r,t:6)
        pool=receiver.receive([req['model']['profile']],dict(req['limits'],output_tokens=1024),data['terms']['ceilings'],x.until(900))

        def grant(ttl):
            deadline=x.until(ttl)
            receiver.send('invite',pool_id=pool['pool_id'],pool_revision=1,recipient='user2',
                terms=dict(data['terms'],models=[req['model']],limits=dict(req['limits'],output_tokens=1024)),expires_at=deadline)
            item,=s.fleet_chat.send('invitations')['items']
            s.fleet_chat.send('accept_invite',**{k:item[k] for k in ('id','revision','confirmation')})
            return deadline
        grant(300)
        chat=s.fleet_chat
        item,=chat.models()
        entity=chat.prepare(dict(selection=item["selection"],operation_id=new_id(),text="Inspect units"))["id"]
        confirmation=s.chats.get(entity)["fleet"]["confirmation"]
        chat.command(entity,"submit",dict(confirmation=confirmation))
        offer=receiver.send("offer")
        key=link(offer)
        receiver.once(offer)
        fresh=Receiver(target,transport,token)
        assert fresh.reconcile(key)["state"]=="ended"
        saved=chat.command(entity,"refresh",{})
        status=fresh.send("status",**key)
        assert len(executions)==1
        assert x.store.entitlement_service.fleet_usage(payer,"tokens")==1025
        assert status["terminal"]["usage"]["tokens"]==1025
        print(len(body.encode()),len(executions),status["terminal"]["outcome"],saved["fleet"]["delivery"],status["acknowledged"])
        if visible is None:
            assert status["terminal"]["outcome"]=="failed" and not saved["messages"][1]["content"]
        else:
            assert status["terminal"]["outcome"]=="succeeded"
            assert status["acknowledged"] is visible
            assert saved["messages"][1]["content"]==body
            assert s.chats.get(entity)["fleet_actions"]["delete"] is visible
            if not visible:
                assert saved["fleet"]["delivery"]=="invalid"
                chat.command(entity,"discard",dict(confirmation=confirmation,seq=status["parts"],attempt=key["attempt"]))
                assert not fresh.send("status",**key)["acknowledged"]
        assert s.chats.get(entity)["fleet_actions"]["delete"]
        assert x.store.entitlement_service.fleet_usage(payer,"tokens")==1025
