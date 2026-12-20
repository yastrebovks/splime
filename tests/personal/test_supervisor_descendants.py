"""Known native descendants cannot disappear from ownership after setsid/exit."""
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import psutil
import pytest

from spl.personal.local_python.supervisor import OwnedProcess, ObservedTree
from spl.personal.local_python.process_guard import kernel_birth, process_metadata
from spl.personal.runtime_recovery import process_state, confirm_end, process_tree
from spl.model_client import write_private
from .test_local_python import python_service, source


def wait_for(predicate, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.025)
    raise AssertionError('The owned descendant did not reach its checkpoint.')


def launch_descendant(tmp_path, *, resistant=False, hold_leader=False):
    child_script = tmp_path / 'child.py'
    ready = tmp_path / 'child-ready.json'
    detach = tmp_path / 'detach'
    detached = tmp_path / 'detached'
    release = tmp_path / 'release-leader'
    child_script.write_text(
        'import json,os,signal,time\nfrom pathlib import Path\nimport psutil\n'
        'from spl.personal.local_python.process_guard import process_metadata\n'
        f'ready=Path({str(ready)!r});detach=Path({str(detach)!r});detached=Path({str(detached)!r})\n'
        f'signal.signal(signal.SIGTERM,signal.SIG_IGN) if {resistant!r} else None\n'
        'memory=bytearray(64<<20)\n'
        'for index in range(0,len(memory),4096):memory[index]=1\n'
        'ready.write_text(json.dumps(process_metadata(psutil.Process())))\n'
        'while not detach.exists():time.sleep(.01)\n'
        'os.setsid();detached.touch()\n'
        'time.sleep(60)\n')
    leader_script = tmp_path / 'leader.py'
    leader_script.write_text(
        'import subprocess,sys,time\nfrom pathlib import Path\n'
        f'subprocess.Popen([sys.executable,"-I",{str(child_script)!r}],'
        'stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n'
        f'detached=Path({str(detached)!r})\n'
        'while not detached.exists():time.sleep(.01)\n'
        f'while {hold_leader!r} and not Path({str(release)!r}).exists():time.sleep(.01)\n')
    process = OwnedProcess(tmp_path / 'owned', [sys.executable, '-I', str(leader_script)],
                           timeout=90, stop_grace=1)
    return process, ready, detach, detached


def cleanup(process, witness):
    # Fixture cleanup has exact birth authority, independent of product END.
    if witness and process_state(witness) == 'alive':
        child = psutil.Process(witness['pid'])
        assert kernel_birth(child) == witness['kernel_started_at']
        child.kill()
    assert process.close(force=True)


@pytest.mark.parametrize('resistant', [False, True])
def test_observed_descendant_stays_owned_after_new_session_and_leader_exit(tmp_path, resistant):
    process, ready, detach, detached = launch_descendant(tmp_path, resistant=resistant)
    witness = None
    try:
        wait_for(ready.exists)
        witness = json.loads(ready.read_text())
        child = psutil.Process(witness['pid'])
        assert process_state(witness) == 'alive'
        assert os.getpgid(child.pid) != child.pid
        # The supervisor positively sampled the child while it was in its
        # owned native group, before the child changes session or loses parent.
        wait_for(lambda: process.status().get('processes', 0) >= 3
                 and process.status().get('memory_bytes', 0) >= 64 << 20)
        if resistant:
            (process.directory / 'force-stop').touch()
        detach.touch()
        wait_for(detached.exists)
        process.process.wait(timeout=8)
        assert process.close()
        assert process_state(witness) == 'absent', {
            'supervisor': process.status(), 'descendant': witness,
            'observed_pgid': os.getpgid(child.pid) if child.is_running() else None,
        }
        tree = process_tree(process.directory, process.identity)
        assert tree and tree['complete'] and tree['limit'] == 32
        assert process.status()['tree_tracking_complete']
    finally:
        cleanup(process, witness)


def test_lost_supervisor_recovers_persisted_detached_descendant_without_replay(tmp_path):
    process, ready, detach, detached = launch_descendant(tmp_path, hold_leader=True)
    witness = None
    try:
        wait_for(ready.exists)
        witness = json.loads(ready.read_text())
        wait_for(lambda: process.status().get('processes', 0) >= 3)
        detach.touch()
        wait_for(detached.exists)
        assert process_state(witness) == 'alive'
        process.process.kill()
        process.process.wait(timeout=5)
        assert not confirm_end(process.directory, process.identity)
        assert confirm_end(process.directory, process.identity, clean_orphan=True)
        assert process_state(witness) == 'absent'
        assert process.status()['exit_confirmed_by'] == 'os_scan'
    finally:
        cleanup(process, witness)


def exited_owner():
    import subprocess
    child = subprocess.Popen([sys.executable, '-I', '-c', 'import time;time.sleep(.2)'])
    identity = process_metadata(psutil.Process(child.pid))
    child.wait(timeout=3)
    return identity


def journal(tmp_path, owner, members):
    write_private(tmp_path / 'job.json', {'owned_tree_tracking': 1, 'process_limit': 32})
    write_private(tmp_path / 'identity.json', {**owner, 'owned_tree_tracking': 1})
    write_private(tmp_path / 'status.json', {'state': 'succeeded', 'exit_confirmed': True})
    value = {'version': 1, 'owner': owner, 'limit': 32, 'complete': True, 'members': members}
    write_private(tmp_path / 'process-tree.json', value)
    return value


@pytest.mark.parametrize('change', ['missing', 'bad_owner', 'duplicate', 'missing_birth',
                                  'incomplete', 'public_file', 'symlink', 'over_bound'])
def test_new_tracking_requires_private_complete_owner_bound_witness(tmp_path, monkeypatch, change):
    owner = exited_owner()
    witness = process_metadata(psutil.Process())
    tree = journal(tmp_path, owner, [witness])
    path = tmp_path / 'process-tree.json'
    if change == 'missing':
        path.unlink()
    elif change == 'bad_owner':
        tree['owner'] = {**owner, 'kernel_started_at': owner['kernel_started_at'] + 1}
        write_private(path, tree)
    elif change == 'duplicate':
        tree['members'].append(witness)
        write_private(path, tree)
    elif change == 'missing_birth':
        tree['members'] = [{key: value for key, value in witness.items() if key != 'kernel_started_at'}]
        write_private(path, tree)
    elif change == 'incomplete':
        tree['complete'] = False
        write_private(path, tree)
    elif change == 'public_file':
        path.chmod(0o644)
    elif change == 'symlink':
        other = tmp_path / 'other.json'
        path.rename(other)
        path.symlink_to(other)
    else:
        tree['limit'] = 0
        write_private(path, tree)
    calls = []
    monkeypatch.setattr('spl.personal.runtime_recovery.stop_observed_processes', lambda *a, **k: calls.append(a))
    assert not confirm_end(tmp_path, owner, clean_orphan=True)
    assert calls == []
    assert process_state(witness) == 'alive'


def test_large_function_job_cannot_fall_back_when_new_tree_journal_is_missing(tmp_path):
    owner = exited_owner()
    journal(tmp_path, owner, [])
    write_private(tmp_path / 'job.json', {'owned_tree_tracking': 1, 'source': 'x' * 131072})
    (tmp_path / 'process-tree.json').unlink()
    assert not confirm_end(tmp_path, owner, clean_orphan=True)


def test_reused_pid_never_inherits_observed_ownership(tmp_path, monkeypatch):
    owner = exited_owner()
    current = process_metadata(psutil.Process())
    previous = {**current, 'kernel_started_at': current['kernel_started_at'] + 1}
    journal(tmp_path, owner, [previous])
    calls = []
    monkeypatch.setattr(psutil.Process, 'terminate', lambda *a: calls.append(a))
    monkeypatch.setattr(psutil.Process, 'kill', lambda *a: calls.append(a))
    assert confirm_end(tmp_path, owner, clean_orphan=True)
    assert calls == [] and process_state(current) == 'alive'


def test_empty_tracker_never_adopts_or_signals_foreign_numeric_group(tmp_path, monkeypatch):
    from spl.personal.local_python import supervisor
    calls = []
    foreign = SimpleNamespace(pid=12345, children=lambda **k: [], terminate=lambda: calls.append('TERM'),
                              kill=lambda: calls.append('KILL'), is_running=lambda: True,
                              status=lambda: psutil.STATUS_RUNNING)
    monkeypatch.setattr(supervisor, 'group_members', lambda group: [foreign])
    monkeypatch.setattr(supervisor.os, 'killpg', lambda *a: calls.append('killpg'))
    tree = ObservedTree(tmp_path, process_metadata(psutil.Process()), 32)
    child = SimpleNamespace(pid=foreign.pid, poll=lambda: 0)
    assert tree.observe(child) == []
    assert not supervisor.end_tree(child, grace=0, observed=tree)
    assert tree.members == {} and calls == []


def test_inaccessible_retained_birth_cannot_publish_positive_end(tmp_path, monkeypatch):
    from spl.personal.local_python import supervisor
    tree = ObservedTree(tmp_path, process_metadata(psutil.Process()), 32)
    witness = {'pid': 12345, 'started_at': 1., 'kernel_started_at': 1.}
    tree.members = {witness['pid']: witness}
    tree.save()
    calls = []
    monkeypatch.setattr('spl.personal.runtime_recovery.process_state', lambda identity: 'unproven')
    monkeypatch.setattr(supervisor, 'group_members', lambda group: [])
    monkeypatch.setattr(supervisor.os, 'killpg', lambda *a: calls.append('killpg'))
    child = SimpleNamespace(pid=54321, poll=lambda: 0)
    assert not supervisor.end_tree(child, grace=0, observed=tree)
    assert tree.complete and tree.members == {witness['pid']: witness}
    assert calls == []


def test_journal_rewrites_only_on_ownership_delta_and_overflow_stays_unknown(tmp_path, monkeypatch):
    from spl.personal.local_python import supervisor
    writes = []
    original = supervisor.write_private
    def save(path, value):
        writes.append(value)
        original(path, value)
    monkeypatch.setattr(supervisor, 'write_private', save)
    tree = ObservedTree(tmp_path, process_metadata(psutil.Process()), 1)
    tree.observe(SimpleNamespace(pid=12345))
    tree.save()
    assert len(writes) == 1
    # Overflow changes only truthfulness of END, not the global process policy.
    members = [SimpleNamespace(pid=123, children=lambda **k: [], status=lambda: psutil.STATUS_RUNNING),
               SimpleNamespace(pid=456, children=lambda **k: [], status=lambda: psutil.STATUS_RUNNING)]
    monkeypatch.setattr(tree, 'active', lambda: members)
    monkeypatch.setattr(supervisor, 'process_metadata', lambda p: {'pid': p.pid, 'kernel_started_at': 1., 'started_at': 1.})
    tree.observe(SimpleNamespace(pid=12345))
    assert len(tree.members) == 1 and not tree.complete
    assert len(writes) == 2


def test_function_jobs_and_sdk_preparation_share_policy_witness_bound(python_service, monkeypatch, tmp_path):
    monkeypatch.setattr(python_service.environment, 'function', lambda saved: (sys.executable, [], str(tmp_path / 'ready')))
    saved = python_service.save(source())
    python_service.approve(saved['id'], {'operation_id': str(uuid4()), 'source_digest': saved['source_digest']})
    row = python_service.run({'operation_id': str(uuid4()), 'solution_id': saved['id'],
                              'arguments': {'n': 2}, 'timeout_seconds': 5})
    wait_for(lambda: python_service._get('tasks', row['id']).get('exit_confirmed'))
    finished = python_service._get('tasks', row['id'])
    assert finished['state'] == 'succeeded' and finished['result'] == 4
    job = json.loads((python_service.root / row['id'] / 'job.json').read_text())
    assert job['owned_tree_tracking'] == 1
    assert job['process_limit'] == python_service.service.host.policy()['limits']['processes']
    preparation = python_service.start_preparation([sys.executable, '-I', '-c', 'pass'], None,
                      operation_id_value=str(uuid4()), timeout=5)
    wait_for(lambda: python_service._get('tasks', preparation['id']).get('exit_confirmed'))
    prepared = json.loads((python_service.root / preparation['id'] / 'job.json').read_text())
    assert prepared['owned_tree_tracking'] == 1 and prepared['process_limit'] == job['process_limit']


def test_failed_native_launch_still_confirms_positive_end_without_tree_replay(tmp_path):
    process = OwnedProcess(tmp_path / 'owned', ['/this-owned-test-command-does-not-exist'], timeout=5)
    try:
        process.process.wait(timeout=5)
        assert process.ended()
        assert process.status()['state'] == 'failed'
        assert process_tree(process.directory, process.identity)['complete']
    finally:
        assert process.close(force=True)


@pytest.mark.parametrize('limit', [False, 0, 257])
def test_invalid_policy_witness_bound_never_starts_process(tmp_path, limit):
    with pytest.raises(ValueError, match='witness bound'):
        OwnedProcess(tmp_path / 'owned', [sys.executable, '-I', '-c', 'pass'], process_limit=limit)
    assert not (tmp_path / 'owned').exists()


def test_maximum_policy_tree_fits_the_existing_bounded_private_reader(tmp_path):
    owner = exited_owner()
    value = journal(tmp_path, owner, [])
    value['limit'] = 256
    value['members'] = [{'pid': 1000000 + index, 'started_at': 1797467000.123456,
                         'kernel_started_at': 1797467000.123456} for index in range(256)]
    write_private(tmp_path / 'process-tree.json', value)
    assert (tmp_path / 'process-tree.json').stat().st_size < 65536
    assert process_tree(tmp_path, owner) == value
