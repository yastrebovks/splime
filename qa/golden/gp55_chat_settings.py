#!/usr/bin/env python3
"""Cached native settings and Metal/CPU switch; a pinned Agent cannot be reloaded."""
from support import Personal,main,wait,APIError
from model_support import prepare,PROFILE
from agent_support import publish,tool,run,pending,decide,finish

def check():
    with Personal() as app:
        app.setup();prepare(app)
        c=app.request('/chats',{'backend':'local','model':PROFILE})
        info=app.request('/chats/'+c['id']+'/settings')
        assert info['maximum_context']>=8192 and info['plan']['memory_bytes']>0
        settings={**info['settings'],'context_tokens':4096,'max_tokens':32,'temperature':.2,'seed':42,'run_on':'gpu'}
        assert info['plan']['gpu_ready'],'Mac GPU must be ready for Metal↔CPU acceptance'
        app.request('/chats/'+c['id'],{'settings':settings,'confirm_reload':True},method='PATCH')
        first=app.request('/chats/'+c['id']+'/send',{'text':'Reply with hello in one short sentence.'});key=first['active']
        final=wait(lambda:app.request('/chats/'+c['id']),lambda x:not x['active'],seconds=90)
        assert final['messages'][-1]['state'] in {'succeeded','length_limit'},final
        native=app.request('/local-ai/generations/'+key)
        assert native['native_request_options']['temperature']==.2 and native['native_request_options']['seed']==42
        assert final['messages'][-1]['backend']=='Metal' and final['messages'][-1]['offloaded_layers']>0
        for backend,expected in [('cpu','CPU'),('gpu','Metal')]:
            value={**settings,'run_on':backend}
            review=app.request('/chats/'+c['id']+'/settings/preview',value)
            assert review['plan']['requires_reload'] and 'Requires reloading' in review['plan']['notice'] and review['plan']['memory_bytes']>0
            app.request('/chats/'+c['id'],{'settings':value,'confirm_reload':True},method='PATCH')
            app.request('/chats/'+c['id']+'/send',{'text':'Reply hello.'})
            final=wait(lambda:app.request('/chats/'+c['id']),lambda x:not x['active'],seconds=90)
            msg=final['messages'][-1]
            assert msg['backend']==expected and (msg['offloaded_layers']==0 if backend=='cpu' else msg['offloaded_layers']>0),msg
        fn=app.approve(app.solution('def add(a: int, b: int) -> int:\n    return a + b\n'))
        agent=publish(app,[tool(fn,'ask')],name='settings hold')
        task=run(app,agent);hold=pending(app,task)
        before=app.request('/local-ai/runtime')['process_identity']
        value={**settings,'context_tokens':8192}
        review=app.request('/chats/'+c['id']+'/settings/preview',value)
        assert review['plan']['blocked'] and review['plan']['requires_reload']
        try:app.request('/chats/'+c['id'],{'settings':value,'confirm_reload':True},method='PATCH')
        except APIError as exc:assert exc.status==409 and exc.value['error']['code']=='model_configuration_busy'
        else:raise AssertionError('Reloaded a model held by an Agent')
        assert app.request('/local-ai/runtime')['process_identity']==before
        cpu={**settings,'run_on':'cpu'}
        review=app.request('/chats/'+c['id']+'/settings/preview',cpu)
        assert review['plan']['blocked']
        try:app.request('/chats/'+c['id'],{'settings':cpu,'confirm_reload':True},method='PATCH')
        except APIError as exc:assert exc.status==409 and exc.value['error']['code']=='model_configuration_busy'
        else:raise AssertionError('Changed backend under a pinned Agent')
        assert app.request('/local-ai/runtime')['process_identity']==before
        shared=app.request('/chats',{'backend':'local','model':PROFILE})
        app.request('/chats/'+shared['id'],{'settings':settings},method='PATCH')
        app.request('/chats/'+shared['id']+'/send',{'text':'Reply hello in one short sentence.'})
        shared=wait(lambda:app.request('/chats/'+shared['id']),lambda x:not x['active'],seconds=20)
        assert shared['messages'][-1]['state'] in {'succeeded','length_limit'}
        decide(app,hold,'deny');finish(app,hold)
        app.request('/chats/'+c['id'],{'settings':settings,'confirm_reload':True,'save_default':True},method='PATCH')
        next_chat=app.request('/chats',{'backend':'local','model':PROFILE})
        assert next_chat['settings']['temperature']==.2 and next_chat['settings']['seed']==42
if __name__=='__main__':main(55,check)
