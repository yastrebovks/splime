"""Host review projects resolver metadata for the exact current interpreter."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from copy import deepcopy

import pytest
from packaging.tags import compatible_tags, cpython_tags

from spl.personal.local_python.service import PythonFailure
from spl.personal.sandbox_dependencies import resolve
from spl.personal.validation import new_id


def _resolve(tmp_path, monkeypatch, packages, *, host=True):
    def prepare(command, env, **kwargs):
        lines=['lock-version = "1.0"']
        for package in packages:
            lines+=['[[packages]]','name = '+json.dumps(package['name']),'version = '+json.dumps(package['version'])]
            for field in ('marker','requires-python'):
                if field in package:lines.append(field+' = '+json.dumps(package[field]))
            for wheel in package['wheels']:
                lines+=['[[packages.wheels]]','url = '+json.dumps(wheel['url']),'size = '+str(wheel['size']),
                        '[packages.wheels.hashes]','sha256 = '+json.dumps(wheel['hashes']['sha256'])]
        Path(command[command.index('--output-file')+1]).write_text('\n'.join(lines)+'\n')
        return {'id':new_id(),'state':'succeeded','exit_confirmed':True}
    monkeypatch.setattr('spl.personal.sandbox_dependencies.uv_binary',lambda:sys.executable)
    return resolve(['pandas','openpyxl'],tmp_path,machine='arm64',python=SimpleNamespace(start_preparation=prepare),operation_id=new_id(),host=host)


def _mac_target(monkeypatch):
    from packaging.markers import default_environment
    environment={**default_environment(),'os_name':'posix','sys_platform':'darwin','platform_system':'Darwin',
                 'platform_machine':'arm64','python_version':'3.13','python_full_version':'3.13.14',
                 'implementation_name':'cpython','implementation_version':'3.13.14'}
    monkeypatch.setattr('packaging.markers.default_environment',lambda:environment.copy())
    tags=list(cpython_tags((3,13),platforms=['macosx_11_0_arm64']))+list(compatible_tags((3,13),interpreter='cp313',platforms=['macosx_11_0_arm64']))
    monkeypatch.setattr('packaging.tags.sys_tags',lambda:iter(tags))


def _captured():
    return json.loads((Path(__file__).parent/'fixtures/host_pylock_marker.json').read_text())['packages']


def test_successful_retained_host_resolver_output_accepts_applicable_python_marker(tmp_path,monkeypatch):
    _mac_target(monkeypatch)
    lock=_resolve(tmp_path,monkeypatch,_captured())
    assert [p['name'] for p in lock['packages']]==['et-xmlfile','numpy','openpyxl','pandas','python-dateutil','tzdata']
    assert lock['total_bytes']==22648308


@pytest.mark.parametrize('condition',["python_full_version >= '3.14'","sys_platform == 'win32'","platform_machine == 'x86_64'"])
def test_host_lock_excludes_non_applicable_branches_before_wheel_selection(tmp_path,monkeypatch,condition):
    _mac_target(monkeypatch);packages=_captured();packages[1]['marker']=condition
    lock=_resolve(tmp_path,monkeypatch,packages)
    assert 'numpy' not in [p['name'] for p in lock['packages']]
    assert lock['total_bytes']==22648308-10744599


@pytest.mark.parametrize('condition',["python_full_version <",'not_a_marker == "yes"','extra == "test"','dependency_groups == "build"',42])
def test_host_unknown_or_invalid_conditions_fail_closed(tmp_path,monkeypatch,condition):
    _mac_target(monkeypatch);packages=_captured();packages[1]['marker']=condition
    with pytest.raises(PythonFailure) as error:_resolve(tmp_path,monkeypatch,packages)
    assert error.value.code=='sandbox_dependency_resolution_failed'


@pytest.mark.parametrize('constraint',['>=3.14','not a version',42])
def test_host_selected_package_must_support_the_exact_python(tmp_path,monkeypatch,constraint):
    _mac_target(monkeypatch);packages=_captured();packages[1]['requires-python']=constraint
    with pytest.raises(PythonFailure) as error:_resolve(tmp_path,monkeypatch,packages)
    assert error.value.code=='sandbox_dependency_resolution_failed'


def test_host_matching_conditions_and_python_constraint_can_coexist(tmp_path,monkeypatch):
    _mac_target(monkeypatch);packages=_captured()
    packages[1].update(marker='python_version == "3.13" and (sys_platform == "darwin" or os_name == "nt")',**{'requires-python':'>=3.13,<3.14'})
    assert len(_resolve(tmp_path,monkeypatch,packages)['packages'])==6


def test_host_duplicate_active_distribution_versions_are_not_merged(tmp_path,monkeypatch):
    _mac_target(monkeypatch);packages=_captured();packages.append(deepcopy(packages[1]))
    with pytest.raises(PythonFailure) as error:_resolve(tmp_path,monkeypatch,packages)
    assert error.value.code=='sandbox_dependency_resolution_failed'


def test_docker_does_not_use_host_markers_for_a_different_runtime(tmp_path,monkeypatch):
    packages=[_captured()[1]]
    with pytest.raises(PythonFailure) as error:_resolve(tmp_path,monkeypatch,packages,host=False)
    assert error.value.code=='sandbox_dependency_resolution_failed'
    assert 'Conditional' in error.value.public_message
