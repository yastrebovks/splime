"""Owner-facing UX state is home-scoped and does not alter runtime fit estimates."""
from types import SimpleNamespace
import pytest
from spl.gpu_hardware import parse_vulkan_summary

def test_cpu_vulkan_devices_are_not_graphics():
    raw='GPU0:\n deviceName = llvmpipe (LLVM 19)\n vendorID = 0x10005\n deviceID = 0\n deviceType = PHYSICAL_DEVICE_TYPE_CPU\nGPU1:\n deviceName = RTX\n vendorID = 0x10de\n deviceID = 1\n deviceType = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU\n'
    result=parse_vulkan_summary(raw)
    assert [d['name'] for d in result['devices']]==['RTX']
    assert result['devices'][0]['index']==1

def test_setup_state_is_home_scoped_and_persistent(store):
    from spl.personal.experience import Experience
    x=Experience(SimpleNamespace(store=store))
    assert x.offer()['open']
    assert not x.offer()['open']
    x.setup({'step':4,'action':'skip'})
    assert Experience(SimpleNamespace(store=store)).setup()['skipped']==[4]
    x.setup({'step':5,'action':'dismiss'})
    assert x.setup()['dismissed'] and not x.offer()['open']

def test_preferences_are_closed_and_persisted(store):
    from spl.personal.experience import Experience
    from spl.personal.local_python.service import PythonFailure
    x=Experience(SimpleNamespace(store=store))
    assert x.preferences()=={'model_sort':'size_asc','hide_unfit':False,'semantic_search':False,'semantic_profile':None,'semantic_allow_load':False,'model_group':'task'}
    assert x.preferences({'model_sort':'size_desc','hide_unfit':True})['hide_unfit']
    with pytest.raises(PythonFailure):x.preferences({'api_key':'must-not-store'})

def test_model_filter_uses_existing_partial_offload_total_fit():
    from spl.personal.local_ai import estimate
    # Current availability is intentionally low; total capacity is a separate fact.
    profile=dict(bytes=7<<30,kv_bytes_per_token=4096,recurrent_bytes=0,quantization='Q4_K_M',layers=32)
    host={'memory':{'total_bytes':8<<30,'available_bytes':1<<30},'gpus':[]}
    soft=estimate(profile,host);required=(7<<30)+(4096*4096)+(512<<20)+(512<<20)
    assert soft['terms']['resident_bytes']==soft['terms']['reserved_bytes']==required
    assert soft['capacity']['bytes']==6<<30 and required>soft['capacity']['bytes']
    assert soft['terms']['physical_minimum_bytes'] is None and soft['status']=='Tight'
    assert soft['capacity']['status']=='Estimate exceeds memory capacity; review or try with warning'
    host['gpus']=[{'id':'0','backend':'Vulkan','available':True,'unified_memory':False,'discrete':True,'memory_bytes':4<<30,'available_memory_bytes':64<<20}]
    partial=estimate(profile,host)
    assert partial['capacity']['status']=='Fits on this computer'
    assert partial['availability']['status']=='Not enough free memory now'
    assert partial['status']=='Tight' and partial['terms']['physical_minimum_bytes'] is None
    assert partial['capacity']['bytes']==6<<30 and partial['terms']['available_bytes']==1<<30
    assert partial['gpu']['vram_bytes']==0 and partial['gpu']['ram_bytes']==required
    from spl.personal.gpu import offload_plan
    total_gpu={k:v for k,v in host['gpus'][0].items() if k!='available_memory_bytes'}
    total=offload_plan(profile,partial,total_gpu,'auto',-1)
    assert total['layers']==15 and total['vram_bytes']==4_076_863_488 and total['ram_bytes']==4_529_848_320
    assert total['ram_bytes']+total['vram_bytes']==required and total['ram_bytes']<=partial['capacity']['bytes']
    host['memory']['total_bytes']=32<<30
    fit=estimate(profile,host)
    assert fit['capacity']['status']=='Fits on this computer'
    assert fit['availability']['status']=='Not enough free memory now'
    assert fit['capacity']['bytes']==30<<30 and fit['terms']['reserved_bytes']==required
    assert fit['terms']['physical_minimum_bytes'] is None and fit['status']=='Tight'

@pytest.mark.parametrize('point',['chat_migration_statement','chat_migration_before_version'])
def test_chat_migration_rolls_back_without_touching_old_rows(tmp_path,ids,point):
    import sqlite3
    from spl.personal import PersonalStore,PersonalError
    from spl.personal.migrations import SCHEMA_VERSION
    from .fixtures.database import legacy_database
    from .test_mcp14_migration import saved,LOCAL_076_TABLES,TASK_TABLES,TELEMETRY_TABLES,TELEMETRY_INPUT_TABLES,TELEMETRY_AUXILIARY_TABLES
    home=tmp_path/'migration';legacy_database(home,ids,26);db=home/'personal.sqlite3';before=saved(db)
    def fault(name):
        if name==point:raise OSError('controlled Chat migration fault')
    with pytest.raises(PersonalError):PersonalStore(home,*ids,reserve_bytes=0,fault=fault)
    assert saved(db)==before
    with PersonalStore(home,*ids,reserve_bytes=0):pass
    version,after=saved(db)
    assert version==SCHEMA_VERSION
    assert {k:after[k] for k in before[1]}==before[1]
    expected_tables={'chats','chat_providers','experience'}|LOCAL_076_TABLES|TASK_TABLES|TELEMETRY_TABLES|TELEMETRY_INPUT_TABLES|TELEMETRY_AUXILIARY_TABLES
    assert expected_tables <= set(after)
    new_tables=expected_tables-set(before[1])
    assert set(after)-set(before[1])==new_tables
    assert all(after[name]==[] for name in new_tables)

@pytest.mark.parametrize('point',['chat_migration_statement','chat_migration_before_version'])
def test_chat_migration_is_atomic_and_leaves_old_rows_unchanged(tmp_path,ids,point):
    from spl.personal import PersonalStore,PersonalError
    from .fixtures.database import legacy_database
    from .test_mcp14_migration import saved,LOCAL_076_TABLES,TASK_TABLES,TELEMETRY_TABLES,TELEMETRY_INPUT_TABLES,TELEMETRY_AUXILIARY_TABLES
    from spl.personal.migrations import SCHEMA_VERSION
    home=tmp_path/'migration';legacy_database(home,ids,26);db=home/'personal.sqlite3'
    before=saved(db);hits=[]
    def fault(name):
        if name==point:hits.append(name);raise OSError('controlled chat schema fault')
    with pytest.raises(PersonalError):PersonalStore(home,*ids,reserve_bytes=0,fault=fault)
    assert hits and saved(db)==before
    with PersonalStore(home,*ids,reserve_bytes=0):pass
    version,after=saved(db)
    assert version==SCHEMA_VERSION
    assert {key:after[key] for key in before[1]}==before[1]
    expected_tables={'experience','chats','chat_providers'}|LOCAL_076_TABLES|TASK_TABLES|TELEMETRY_TABLES|TELEMETRY_INPUT_TABLES|TELEMETRY_AUXILIARY_TABLES
    assert expected_tables <= set(after)
    new_tables=expected_tables-set(before[1])
    assert set(after)-set(before[1])==new_tables
    assert all(not after[key] for key in new_tables)
