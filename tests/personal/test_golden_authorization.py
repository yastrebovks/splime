"""A native gate must not execute Docker-only scenarios or claim their success."""
from pathlib import Path
import io
import json
import os
import runpy
import subprocess
import sys
import ast

import pytest


GOLDEN = Path(__file__).parents[2] / 'qa/golden'
DOCKER = ('gp41_docker_sandbox.py', 'gp42_sandbox_network.py', 'gp64_task_models.py')


@pytest.mark.parametrize('enabled', [False, True])
def test_shell_runs_every_authorized_scenario_and_reports_other_scope(tmp_path, enabled):
    folder = tmp_path / 'spl/qa/golden'
    folder.mkdir(parents=True)
    (tmp_path / 'qa').symlink_to(tmp_path / 'spl/qa', target_is_directory=True)
    script = folder / 'run_all.sh'
    script.write_text((GOLDEN / 'run_all.sh').read_text())
    (folder/'native_scope.py').write_text((GOLDEN/'native_scope.py').read_text())
    names = ('gp1_python.py', *DOCKER, 'gp45_personal_overhead.py','gp66_task_models.py','gp67_task_models.py','gp82_fresh_placement.py','gp84_shortlist.py')
    for name in names:
        (folder / name).write_text("from pathlib import Path\nPath(__file__).with_suffix('.called').touch()\nprint('GP fixture PASS')\n")
    env = {**os.environ, 'SPL_GOLDEN_PYTHON': sys.executable,
           'SPL_GOLDEN_DOCKER': '1' if enabled else '0', 'SPL_GOLDEN_LINUX_TINY': '0'}
    result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    called = {path.with_suffix('.py').name for path in folder.glob('*.called')}
    assert called == set(names)-set(() if enabled else DOCKER)
    for name in DOCKER:
        assert (name + ' NOT_RUN:') in result.stdout if not enabled else 'NOT_RUN' not in result.stdout


@pytest.mark.parametrize('enabled', [False, True])
def test_runner_records_authorization_and_keeps_complete_sdk_and_locale_commands(tmp_path, monkeypatch, enabled):
    monkeypatch.syspath_prepend(str(GOLDEN))
    calls = []
    class Process:
        def __init__(self, command, **kwargs):
            calls.append((command, kwargs))
            self.stdout = io.BytesIO(b'GP fixture PASS\n')
        def wait(self): return 0
    monkeypatch.setattr(subprocess, 'Popen', Process)
    monkeypatch.setattr('platform.system', lambda: 'Darwin')
    monkeypatch.setattr('shutil.which', lambda _: '/existing/node')
    monkeypatch.setenv('SPL_GOLDEN_EVIDENCE', str(tmp_path))
    monkeypatch.setattr(sys, 'argv', [str(GOLDEN / 'run_macos_full.py'), '--components', 'sdk', *(['--with-docker'] if enabled else [])])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(GOLDEN / 'run_macos_full.py'), run_name='__main__')
    assert result.value.code == 0
    summary = json.loads((tmp_path / 'full-results.json').read_text())
    assert summary['complete'] and summary['passed']
    if enabled:assert summary['not_run']==[]
    else:
        assert {v['script'] for v in summary['not_run'] if 'script' in v}==set(DOCKER)|{'gp66_task_models.py','gp67_task_models.py','gp82_fresh_placement.py','gp84_shortlist.py'}
        assert any(v.get('component')=='sdk' for v in summary['not_run'])
    assert [item['name'] for item in summary['components']] == ['goldens', 'sdk', 'task-locale']
    sdk = calls[1][0]
    assert sdk[-2:] == ['tests', '-q']
    assert ('not docker' in sdk) is not enabled
    assert calls[0][1]['env']['SPL_GOLDEN_DOCKER'] == ('1' if enabled else '0')
    assert calls[-1][1]['env']['LC_ALL'] == 'ru_RU.UTF-8'
    assert {'tests/personal/test_sources.py','tests/personal/test_source_worker.py',
            'tests/personal/test_portable_source_snapshot.py','tests/personal/test_result_presentation.py',
            'tests/personal/test_final_results_ui.py','tests/personal/test_process_workspace_ui.py'} <= set(calls[-1][0])


def test_all_85_entrypoints_are_in_the_explicit_reviewed_inventory(monkeypatch):
    monkeypatch.syspath_prepend(str(GOLDEN));import native_scope
    assert set(native_scope.KNOWN_GOLDENS)=={p.name for p in GOLDEN.glob('gp[0-9]*_*.py')}
    assert 'gp85_function_info.py' in native_scope.KNOWN_GOLDENS
    assert len(set(native_scope.KNOWN_GOLDENS)-{'gp85_function_info.py'})==84
    assert len(native_scope.KNOWN_GOLDENS)==85


def test_unknown_future_entrypoint_fails_closed_before_its_body(tmp_path):
    p=tmp_path/'gp999_unknown.py';p.write_text("raise AssertionError('body must not run')\n")
    done=subprocess.run([sys.executable,str(GOLDEN/'native_scope.py'),'run',str(p)],capture_output=True,text=True,env={**os.environ,'SPL_GOLDEN_DOCKER':'0'})
    assert done.returncode and 'review authorization before execution' in done.stderr and 'body must not run' not in done.stderr


def test_missed_selector_cannot_launch_docker_and_the_tripwire_is_not_a_skip(tmp_path):
    p=tmp_path/'gp1_python.py';marker=tmp_path/'executed';fake=tmp_path/'docker'
    fake.write_text('#!/bin/sh\ntouch '+str(marker)+'\n');fake.chmod(0o700)
    p.write_text('import subprocess\nsubprocess.run(['+repr(str(fake))+',"run","fixture"],check=True)\n')
    done=subprocess.run([sys.executable,str(GOLDEN/'native_scope.py'),'run',str(p)],capture_output=True,text=True,env={**os.environ,'SPL_GOLDEN_DOCKER':'0'})
    assert done.returncode and 'NATIVE_SCOPE_BLOCKED' in done.stderr and not marker.exists()


def test_engine_mutation_tripwire_and_explicit_docker_mode_without_an_engine(monkeypatch):
    namespace=runpy.run_path(str(GOLDEN/'native_scope.py'));audit=namespace['_audit']
    connection=type('UnixConnection',(),{'__module__':'spl.daemon.docker_source'})()
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0')
    with pytest.raises(PermissionError):audit('http.client.send',(connection,b'POST /v1.47/containers/create HTTP/1.1\r\n'))
    audit('http.client.send',(connection,b'GET /v1.47/info HTTP/1.1\r\n'))
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','1')
    audit('http.client.send',(connection,b'POST /v1.47/containers/create HTTP/1.1\r\n'))


@pytest.mark.parametrize('event,args',[
    ('os.system',(b'docker run fixture',)),
    ('os.exec',('/no-such/docker',['docker','run','fixture'],{})),
    ('os.posix_spawn',('/bin/sh',['sh','-c','docker run fixture'],{})),
    ('subprocess.Popen',('/bin/sh',['sh','-c','docker run fixture'],None,None)),
])
def test_shell_and_exec_mutations_are_also_prelaunch_tripwires(monkeypatch,event,args):
    audit=runpy.run_path(str(GOLDEN/'native_scope.py'))['_audit']
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0')
    with pytest.raises(PermissionError):audit(event,args)
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','1');audit(event,args)


def test_task_setup_is_blocked_before_any_docker_request_and_mixed_host_is_retained(monkeypatch,capsys):
    monkeypatch.syspath_prepend(str(GOLDEN));import task_models_support,native_scope
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0')
    class App:
        def request(self,*a,**k):pytest.fail('A Docker setup request reached the service')
    with pytest.raises(PermissionError):task_models_support.setup(App(),'fixture','docker')
    with pytest.raises(PermissionError):task_models_support.gp64()
    assert native_scope.placements(66)==('host',) and 'NOT_RUN' in capsys.readouterr().out
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','1');assert native_scope.placements(66)==('host','docker')


def test_owner_helper_rejects_docker_install_and_generated_execution_before_http(monkeypatch):
    monkeypatch.syspath_prepend(str(GOLDEN));from support import Personal
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0');app=object.__new__(Personal)
    with pytest.raises(PermissionError):app.request('/local-ai/models/fixture/install',{'placement':'docker'})
    with pytest.raises(PermissionError):app.run({'trust_mode':'docker_sandbox'},{})


def test_mixed_ocr_runs_original_host_assertions_and_reports_docker_not_run(monkeypatch):
    monkeypatch.syspath_prepend(str(GOLDEN));import task_models_support as tasks
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0');setups=[];observed={}
    class App:
        cancelled=False
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def request(self,path,body=None):
            if path=='/task-models/run':return {'id':'accepted'}
            if path.endswith('/cancel'):self.cancelled=True;return {}
            if path=='/task-models/accepted':return {'id':'accepted','state':'partial' if self.cancelled else 'running','completed_units':1,'end_confirmed':self.cancelled,'result':{'pages':[{'text':'729314'}]}}
            assert path=='/local-ai/runtime/unload';return {}
    monkeypatch.setattr(tasks,'Personal',App)
    monkeypatch.setattr(tasks,'setup',lambda app,entity,placement:setups.append((entity,placement)))
    monkeypatch.setattr(tasks,'qualify',lambda *a:{'state':'succeeded'})
    monkeypatch.setattr(tasks,'upload',lambda *a:{'media_ref':'fixture'})
    monkeypatch.setattr(tasks,'run',lambda *a:{'result':{'pages':[{'text':'729314'},{'text':'729314'}]}})
    monkeypatch.setattr(tasks,'note',lambda number,value:observed.update(value))
    tasks.gp66()
    assert setups==[('glm-ocr','host')]
    assert observed['host']['pdf_pages']==2 and observed['host']['stop_state']=='partial'
    assert observed['docker']['status']=='NOT_RUN'


def test_shortlist_transitive_native_codecs_keep_all_host_formats(monkeypatch):
    monkeypatch.syspath_prepend(str(GOLDEN));import task_shortlist_support as short
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0');setups=[]
    monkeypatch.setattr(short,'setup',lambda app,profile,placement:setups.append((profile,placement)))
    def upload(app,name):
        suffix=name.rsplit('.',1)[1];return {'media_ref':'fixture','media_type':{'ogg':'audio/ogg','webm':'video/webm','mp4':'video/mp4'}[suffix]}
    monkeypatch.setattr(short,'upload',upload)
    monkeypatch.setattr(short,'run',lambda *a:{'result':{'text':'real assertion fixture','duration_s':5},'placement':'host','end_confirmed':True})
    rows=short.check_input_codecs(object())
    assert setups==[('whisper-base','host')] and [r['input'] for r in rows]==['ogg','webm','mp4']
    assert all(r['end_confirmed'] for r in rows)


@pytest.mark.parametrize('name',['core/test_isolated_artifact_inputs.py','core/test_isolated_artifact_outputs.py','core/test_node_runtime.py','daemon/test_daemon_runtime_integration.py','daemon/test_docker_isolation_lifecycle.py'])
def test_sdk_collection_availability_does_not_probe_under_explicit_native_scope(name,monkeypatch):
    path=GOLDEN.parents[1]/'tests'/name;tree=ast.parse(path.read_text())
    node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_docker_available')
    class Tripwire:
        def __getattr__(self,name):pytest.fail('Collection attempted Docker '+name)
    namespace={'os':os,'shutil':Tripwire(),'subprocess':Tripwire()}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),namespace)
    monkeypatch.setenv('SPL_GOLDEN_DOCKER','0');assert namespace['_docker_available']() is False


def test_gp60_uses_authentic_historical27_and_preserves_exact_approved_rows(tmp_path,ids,monkeypatch):
    import sqlite3
    from spl.personal import PersonalStore,migrations,new_id
    monkeypatch.syspath_prepend(str(GOLDEN));from task_models_support import legacy27_fixture
    home=tmp_path/'migration';database=home/'personal.sqlite3'
    row=(new_id(),new_id(),new_id(),json.dumps({'state':'approved','source':'def retained(value): return value + 1'}))
    with PersonalStore(home,*ids,reserve_bytes=0) as current:
        with current.transaction() as c:c.execute('INSERT INTO function_versions VALUES(?,?,?,?)',row)
    schema=legacy27_fixture(database)
    with sqlite3.connect(database) as c:
        assert c.execute('PRAGMA user_version').fetchone()[0]==27
        assert not c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'telemetry_%' OR name='media_objects'").fetchall()
        assert c.execute('SELECT * FROM function_versions').fetchall()==[row]
        assert '5242880' in c.execute("SELECT sql FROM sqlite_master WHERE name='agent_runs'").fetchone()[0]
        assert '5242880' in c.execute("SELECT sql FROM sqlite_master WHERE name='chats'").fetchone()[0]
    with PersonalStore(home,*ids,reserve_bytes=0) as upgraded:
        assert upgraded.opened_schema_version==27 and upgraded.health()['schema_version']==migrations.SCHEMA_VERSION
        with upgraded.transaction() as c:
            assert c.execute('SELECT * FROM function_versions').fetchall()[0][:]==row
            assert c.execute('SELECT count(*) FROM task_model_runs').fetchone()[0]==0
            assert c.execute("SELECT name FROM sqlite_master WHERE name='telemetry_state'").fetchone()
    with sqlite3.connect(database) as c:c.execute('PRAGMA user_version=34')
    with pytest.raises(AssertionError):legacy27_fixture(database)
    with sqlite3.connect(database) as c:assert c.execute('PRAGMA user_version').fetchone()[0]==34
