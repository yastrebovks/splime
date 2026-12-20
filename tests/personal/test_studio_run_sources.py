"""Original input presentation is scoped readback, never a new media grant."""
from copy import deepcopy
import hashlib
from io import BytesIO
import pytest
from PIL import Image
from .test_local_python import python_service
from .test_local_control import local, login
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure


def upload(service, filename, color='blue', scope=None):
    raw=BytesIO(); Image.new('RGB',(24,16),color).save(raw,'PNG'); raw=raw.getvalue()
    scope=scope or ('owner',service.store.owner_id)
    job=service.media.start({'operation_id':new_id(),'filename':filename,'bytes':len(raw)},scope)
    service.media.chunk(job['id'],raw,0,hashlib.sha256(raw).hexdigest(),scope)
    return service.media.finish(job['id'],hashlib.sha256(raw).hexdigest(),scope)['media_ref']


def saved_run(service, inputs, *, entity=None, actual=None, previous=None):
    entity=entity or new_id()
    run={'id':entity,'kind':'preset','name':'Saved input','state':'succeeded','end_confirmed':True,
         'snapshot':{'config':{'kind':'native','task':'vision.describe'},'inputs':inputs},
         'steps':[{'id':'step','state':'succeeded','result':{'text':'**Blue**'},
                   'actual_input':actual if actual is not None else inputs,
                   'previous_attempts':previous or []}]}
    service.studio.write('studio-run/'+entity,run)
    return run


def count_refs(service):
    with service.store.transaction() as c:
        return c.execute('SELECT COUNT(*) FROM media_refs').fetchone()[0]


def test_saved_sources_keep_exact_order_names_and_metadata_without_writes(python_service):
    service=python_service.service; entity=new_id(); scope=('preset',entity)
    one=upload(service,'first.png'); two=upload(service,'second.png','red')
    inputs=service.media.bind({'images':[one,two,one]},('owner',service.store.owner_id),scope,preserve_filename=True)
    original=saved_run(service,inputs,entity=entity); before=deepcopy(original); refs=count_refs(service)
    view=service.studio.run_view(entity)
    assert [m['filename'] for m in view['input_media']]==['first.png','second.png']
    assert [m['media_ref'] for m in view['input_media']]==inputs['images'][:2]
    assert all(m['media_type']=='image/png' and m['width']==24 and m['height']==16 for m in view['input_media'])
    assert view['steps'][0]['input_media']==view['input_media']
    assert service.studio.read('studio-run/'+entity)==before and count_refs(service)==refs
    assert service.studio.history()[0]==before


def test_actual_and_previous_attempt_sources_do_not_borrow_current_inputs(python_service):
    service=python_service.service; entity=new_id(); scope=('preset',entity)
    owner=('owner',service.store.owner_id)
    a=upload(service,'original.png'); b=upload(service,'later.png','red')
    a=service.media.bind(a,owner,scope,preserve_filename=True); b=service.media.bind(b,owner,scope,preserve_filename=True)
    saved_run(service,{'images':[b]},entity=entity,actual={'images':[b]},previous=[{'actual_input':{'images':[a]}},{'result':'legacy without recorded inputs'}])
    view=service.studio.run_view(entity)
    assert view['steps'][0]['input_media'][0]['filename']=='later.png'
    assert view['steps'][0]['previous_attempts'][0]['input_media'][0]['filename']=='original.png'
    assert 'input_media' not in view['steps'][0]['previous_attempts'][1]


def test_missing_or_wrong_scope_sources_never_disclose_names_or_guess_by_digest(python_service):
    service=python_service.service; entity=new_id()
    private=upload(service,'private.png')
    missing='media:'+'a'*64+'.'+new_id()
    saved_run(service,{'images':[private,missing]},entity=entity)
    view=service.studio.run_view(entity)
    assert view['input_media']==[{'media_ref':private,'available':False},{'media_ref':missing,'available':False}]
    assert 'private.png' not in str(view)


def test_unrelated_metadata_failure_is_not_hidden(python_service,monkeypatch):
    service=python_service.service; ref='media:'+'b'*64+'.'+new_id(); run=saved_run(service,{'images':[ref]})
    def failure(*args): raise PythonFailure('media_storage_limit',409,'Storage needs attention.')
    monkeypatch.setattr(service.media,'metadata',failure)
    with pytest.raises(PythonFailure) as exc:service.studio.run_view(run['id'])
    assert exc.value.code=='media_storage_limit'


@pytest.mark.asyncio
async def test_owner_http_returns_sources_without_new_grants_and_keeps_auth_boundary(local):
    service,auth,_,app=local; entity=new_id(); owner=('owner',service.store.owner_id)
    ref=upload(service,'HTTP source.png'); ref=service.media.bind(ref,owner,('preset',entity),preserve_filename=True)
    run=saved_run(service,{'images':[ref]},entity=entity); refs=count_refs(service)
    client,headers=await login(app,auth)
    response=await client.get('/personal/v1/studio/runs/'+entity,headers=headers)
    assert response.status_code==200
    body=(await response.get_json())['data']; assert body['input_media'][0]['filename']=='HTTP source.png'
    assert count_refs(service)==refs and service.studio.read('studio-run/'+entity)==run
    denied=await app.test_client().get('/personal/v1/studio/runs/'+entity,headers={'Host':headers['Host']})
    assert denied.status_code in {401,403} and count_refs(service)==refs
