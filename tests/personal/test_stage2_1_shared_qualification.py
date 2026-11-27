from .test_local_python import python_service
from spl.personal.model_qualification import Qualifications
from spl.personal.validation import new_id
from types import SimpleNamespace
import time

def test_new_home_reads_only_exact_successful_qualification(python_service,tmp_path):
    ai=python_service.service.local_ai;ai.cache=tmp_path/'cache';ai.cache.mkdir()
    q=Qualifications(ai);entity=new_id();key,_=q.identity('qwen3.5-4b')
    q.jobs[entity]={'id':entity,'revision':0,'profile_id':'qwen3.5-4b','created_at':time.time(),'identity_digest':key,'state':'checking','end_confirmed':False,'status':None}
    q._update(entity,state='succeeded',end_confirmed=True,status='Runs well',metrics={'ttft_seconds':.2})
    other=SimpleNamespace(**{k:getattr(ai,k) for k in ['cache','lock','profile','service','snapshot','resident_limit','hardware_view']})
    other.root=tmp_path/'other-home';other.root.mkdir()
    shared=Qualifications(other).summary('qwen3.5-4b')
    assert shared and shared['id']==entity and not shared['stale'] and shared['shared_on_computer']
    limits={**ai.service.host.policy()['limits'],'model_context_tokens':32768}
    assert Qualifications(other).summary('qwen3.5-4b',limits=limits) is None
