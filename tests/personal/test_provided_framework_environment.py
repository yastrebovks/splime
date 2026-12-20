"""Explicit SDK requirements use the verified provided interpreter only."""
import json
import sys
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import pytest

from spl import runtime_environment as runtime
from spl.personal.local_python import environment


def prepared(tmp_path):
    manager=environment.Environment(tmp_path)
    environment.write_json(manager.root/'environment.json', {'state':'ready','python':sys.executable,
        'version':[3,13,14],'base_python':sys.executable})
    return manager


def installed(monkeypatch, **versions):
    monkeypatch.setattr(runtime,'installed_framework_distribution',lambda:SimpleNamespace(version=versions['splime']))
    def version(name):
        if name not in versions:raise metadata.PackageNotFoundError(name)
        return versions[name]
    monkeypatch.setattr(runtime.importlib.metadata,'version',version)


def test_explicit_framework_uses_provided_interpreter_without_installing(monkeypatch,tmp_path):
    installed(monkeypatch,splime='0.6.3',httpx='0.28.1')
    manager=prepared(tmp_path)
    solution={'id':'reviewed','dependencies':['splime==0.6.3','httpx==0.28.1']}
    assert manager.function(solution)==(sys.executable,[],None)
    assert not (manager.root/'environments').exists()
    # Every admission rechecks the actual packages, even for an existing ID.
    installed(monkeypatch,splime='0.6.3',httpx='0.28.2')
    with pytest.raises(environment.EnvironmentError,match='httpx==0.28.1.*0.28.2'):
        manager.function(solution)


def test_source_egg_metadata_does_not_override_verified_framework_authority(monkeypatch,tmp_path):
    monkeypatch.setattr(runtime,'installed_framework_distribution',lambda:SimpleNamespace(version='0.7.3'))
    versions={'splime':'0.7.0','httpx':'0.28.1'}
    monkeypatch.setattr(runtime.importlib.metadata,'version',lambda name:versions[name])
    manager=prepared(tmp_path)
    solution={'id':'reviewed','dependencies':['splime==0.7.3','httpx==0.28.1']}
    assert manager.function(solution)==(sys.executable,[],None)
    assert not (manager.root/'environments').exists()
    versions['httpx']='0.28.2'
    with pytest.raises(environment.EnvironmentError,match='httpx==0.28.1.*0.28.2'):
        manager.function(solution)
    with pytest.raises(environment.EnvironmentError,match='splime==0.7.0.*0.7.3'):
        manager.function({'id':'stale','dependencies':['splime==0.7.0']})


@pytest.mark.parametrize('versions,message', [
    ({'splime':'0.6.4','httpx':'0.28.1'},'splime==0.6.3'),
    ({'splime':'0.6.3'},'missing httpx==0.28.1'),
])
def test_incompatible_framework_or_missing_package_never_creates_environment(monkeypatch,tmp_path,versions,message):
    installed(monkeypatch,**versions);manager=prepared(tmp_path)
    with pytest.raises(environment.EnvironmentError,match=message):
        manager.function({'id':'reviewed','dependencies':['splime==0.6.3','httpx==0.28.1']})
    assert not (manager.root/'environments').exists()


def test_provided_interpreter_cannot_bypass_an_artifact_placement(tmp_path):
    manager=prepared(tmp_path)
    for extra in ({'code_placement':{'placement':'host'}},{'dependency_lock':{'packages':[]}}):
        with pytest.raises(environment.EnvironmentError,match='exact artifact lock'):
            manager.function({'id':'reviewed','dependencies':['splime==0.6.3'],**extra})


def test_nonframework_managed_environment_is_unchanged(tmp_path):
    manager=prepared(tmp_path)
    assert manager.function({'id':'stdlib','dependencies':[]})==(sys.executable,[],None)
    python,commands,ready=manager.function({'id':'thirdparty','dependencies':['httpx==0.28.1']})
    assert Path(python).parent.parent==manager.root/'environments'/'thirdparty'
    assert len(commands)==2 and commands[1]['phase']=='installing_dependencies'
    assert 'httpx==0.28.1' in commands[1]['command']
    assert ready.endswith('personal-ready.json')


def test_runner_rechecks_framework_before_source_execution(monkeypatch,tmp_path):
    from spl.personal.local_python import runner
    marker=tmp_path/'executed'
    source=tmp_path/'user.py';source.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\ndef main():return 1\n')
    job={'provided_framework':True,'dependencies':['splime==0.6.3'],'source_path':str(source),
         'worker_result':str(tmp_path/'result.json'),'filename':'user.py','entrypoint':'main','arguments':{}}
    path=tmp_path/'job.json';path.write_text(json.dumps(job))
    monkeypatch.setattr(sys,'argv',['runner.py',str(path)])
    monkeypatch.setattr(sys,'excepthook',sys.excepthook)
    installed(monkeypatch,splime='0.6.4')
    with pytest.raises(ValueError,match='splime==0.6.3'):
        runner.main()
    assert not marker.exists() and not Path(job['worker_result']).exists()
