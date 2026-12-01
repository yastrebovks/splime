"""Iteration 2: closed sampling options and safe per-conversation runtime changes."""
from types import SimpleNamespace
from copy import deepcopy
import pytest
from .test_local_python import python_service as python_service
from spl.personal.chat_settings import checked_settings,defaults,runtime_plan
from spl.personal.local_ai import completion_options
from spl.personal.local_python.service import PythonFailure

def test_sampling_reaches_the_native_options_without_silent_loss():
    value={'temperature':.2,'top_p':.9,'top_k':30,'min_p':.05,'repeat_penalty':1.1,'presence_penalty':.3,'frequency_penalty':.4,'seed':42,'stop':['END']}
    assert all(completion_options(value,[])[k]==v for k,v in value.items())

@pytest.mark.parametrize('bad',[{'temperature':float('nan')},{'top_k':1.2},{'min_p':2},{'seed':True},{'stop':['']},{'run_on':'surprise'},{'context_tokens':99999999}])
def test_settings_refuse_unsupported_or_unbounded_values(bad):
    with pytest.raises(PythonFailure):checked_settings(bad,{'context_tokens':32768},'local')

def test_defaults_are_bounded_and_publisher_recommendations_win():
    p={'context_tokens':32768,'recommended_sampling':{'temperature':.6,'top_p':.95}}
    s=defaults(p,'local')
    assert s['temperature']==.6 and s['max_tokens']>1024 and s['max_tokens']<s['context_tokens']
    assert s['run_on']=='auto'

def test_remote_subset_never_promises_llama_specific_controls():
    s=defaults({},'remote')
    assert not {'top_k','min_p','repeat_penalty','run_on','gpu_layers','thinking'}&s.keys()
    with pytest.raises(PythonFailure):checked_settings({'gpu_layers':2},{},'remote')

def test_runtime_plan_reuses_fit_and_warns_before_reloading_a_held_model():
    profile={'id':'fixture','bytes':2<<30,'kv_bytes_per_token':1024,'quantization':'Q4_K_M','layers':32,'context_tokens':32768}
    host={'memory':{'total_bytes':16<<30,'available_bytes':8<<30},'gpus':[]}
    ai=SimpleNamespace(profile=lambda _:profile,hardware_view=lambda:host,loaded={'profile_id':'fixture','context_tokens':4096,'backend':'CPU','load_seconds':2},slots=[{'busy':False}])
    ai.owner=SimpleNamespace(pinned=lambda _:True)
    service=SimpleNamespace(local_ai=SimpleNamespace(runtime_for=lambda _:ai),host=SimpleNamespace(policy=lambda:{'limits':{'model_slots':1,'gpu_device':-1}}))
    plan=runtime_plan(service,'fixture',{**defaults(profile,'local'),'context_tokens':8192})
    assert plan['requires_reload'] and plan['blocked'] and plan['memory_bytes']>profile['bytes']
    assert 'reloading' in plan['notice'] and 'Agent' in plan['reason']

def test_reusing_a_model_releases_the_pin_lock_before_reading_runtime(python_service,monkeypatch):
    ai=python_service.service.local_ai.runtime_for('qwen3.5-4b')
    config={'context_tokens':4096,'run_on':'auto','gpu_layers':-1}
    ai.loaded={'profile_id':'qwen3.5-4b','state':'loaded','context_tokens':4096,'configuration':config}
    def runtime():
        assert not ai.owner.pin_lock._is_owned(),'Runtime reads Store; holding pin_lock here inverts Agent maintenance lock order.'
        return {'reused':True}
    monkeypatch.setattr(ai,'runtime',runtime)
    try:assert ai._load({'profile_id':'qwen3.5-4b','configuration':config})=={'reused':True}
    finally:ai.loaded=None
