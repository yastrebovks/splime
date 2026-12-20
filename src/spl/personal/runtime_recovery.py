"""Positive OS evidence for owned process END, including a lost supervisor.

A PID is never authority to signal. A live orphan must match the complete
persisted launch witness before any process in its tree is touched.
"""
from pathlib import Path
import json
import math
import os
import stat
import time

import psutil

from .local_python.environment import write_json
from .local_python.process_guard import kernel_birth, process_metadata


def read_record(path):
    from spl.model_client import private_json
    try:
        value = private_json(Path(path), limit=65536)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def process_state(identity):
    """absent includes PID reuse; inaccessible is deliberately not absence."""
    if not identity or type(identity.get('pid')) is not int:
        return 'unproven'
    try:
        process = psutil.Process(identity['pid'])
        if process.status() == psutil.STATUS_ZOMBIE:
            return 'absent'
        if 'kernel_started_at' in identity:
            expected = identity['kernel_started_at']
            if type(expected) not in (int, float) or not math.isfinite(expected) or expected < 0:
                return 'unproven'
            observed = kernel_birth(process)
            if observed is None:
                return 'unproven'
            return 'alive' if observed == expected else 'absent'
        # Existing persisted records retain their exact legacy interpretation.
        if type(identity.get('started_at')) not in (int, float):
            return 'unproven'
        if process.create_time() != identity['started_at']:
            return 'absent'
        return 'alive'
    except psutil.NoSuchProcess:
        return 'absent'
    except psutil.AccessDenied:
        return 'unproven'


def same_process(left, right):
    """Compare persisted launch authority, never a PID alone."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if type(left.get('pid')) is not int or left.get('pid') != right.get('pid'):
        return False
    key = 'kernel_started_at' if 'kernel_started_at' in left or 'kernel_started_at' in right else 'started_at'
    value = left.get(key)
    return (type(value) in (int, float) and math.isfinite(value) and value >= 0
            and type(right.get(key)) in (int, float) and right[key] == value)


def process_tree(directory, identity):
    """A bounded journal of positively observed native ownership, or fail closed.

    Old jobs have no tree journal. They retain their original group-based END
    semantics; a newly declared tracker cannot silently fall back to that path.
    """
    directory = Path(directory)
    job = read_record(directory / 'job.json') or {}
    owner = read_record(directory / 'identity.json') or {}
    tracking_required = (job.get('owned_tree_tracking') == 1
                         or same_process(owner, identity) and owner.get('owned_tree_tracking') == 1)
    path = directory / 'process-tree.json'
    if not path.exists():
        return False if tracking_required or path.is_symlink() else None
    try:
        before = path.lstat()
        parent = directory.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_mode & 0o077 or not stat.S_ISDIR(parent.st_mode)
                or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
            return False
        tree = read_record(path)
        after = path.lstat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            return False
    except OSError:
        return False
    if (not tree or tree.get('version') != 1 or tree.get('complete') is not True
            or not same_process(tree.get('owner'), identity)
            or 'kernel_started_at' not in tree['owner']
            or type(tree.get('limit')) is not int or not 1 <= tree['limit'] <= 256
            or not isinstance(tree.get('members'), list) or len(tree['members']) > tree['limit']):
        return False
    seen = set()
    for member in tree['members']:
        if (not isinstance(member, dict) or type(member.get('pid')) is not int
                or member['pid'] <= 1 or member['pid'] in seen
                or 'kernel_started_at' not in member
                or not same_process(member, member) or member['pid'] == identity.get('pid')):
            return False
        seen.add(member['pid'])
    return tree


def stop_observed_processes(members, *, grace=1):
    """Drain retained exact births, including descendants which changed session.

    The earlier positive ancestry/group observation is the authority. A later
    argv or PGID change cannot revoke it, and PID reuse cannot inherit it.
    """
    owned = {}
    try:
        for identity in members:
            state = process_state(identity)
            if state == 'unproven':
                return False
            if state != 'alive':
                continue
            process = psutil.Process(identity['pid'])
            if process_state(identity) != 'alive':
                continue
            owned[process.pid] = process
            for child in process.children(recursive=True):
                owned[child.pid] = child
        for process in owned.values():
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(list(owned.values()), timeout=grace)
        for process in alive:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(alive, timeout=2)
    except (PermissionError, psutil.AccessDenied, psutil.NoSuchProcess):
        return False
    for process in owned.values():
        try:
            if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                return False
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            return False
    return all(process_state(identity) == 'absent' for identity in members)


def worker_witness(child, command):
    process = psutil.Process(child.pid)
    return {**process_metadata(process),
            'pgid': os.getpgid(child.pid), 'executable': process.exe(),
            'command': list(command)}


def group_empty(group):
    if type(group) is not int or group <= 1:
        return False
    for process in psutil.process_iter(['pid', 'status']):
        try:
            if os.getpgid(process.pid) == group and process.status() != psutil.STATUS_ZOMBIE:
                return False
        except (ProcessLookupError, psutil.NoSuchProcess):
            continue
        except (PermissionError, psutil.AccessDenied):
            return False
    return True


def matches_worker(witness):
    if process_state(witness) != 'alive' or not witness.get('command') or not witness.get('executable'):
        return False
    try:
        process = psutil.Process(witness['pid'])
        return (os.getpgid(process.pid) == witness.get('pgid')
                and process.exe() == witness['executable']
                and process.cmdline() == witness['command'])
    except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def stop_orphan(witness, *, grace=1):
    if not matches_worker(witness):
        return False
    leader = psutil.Process(witness['pid'])
    # psutil Process signal methods check create_time again, fencing PID reuse.
    try:
        members = {p.pid: p for p in [leader, *leader.children(recursive=True)]}
        for process in psutil.process_iter(['pid']):
            try:
                if os.getpgid(process.pid) == witness['pgid']:
                    members[process.pid] = process
            except (ProcessLookupError, psutil.NoSuchProcess):
                continue
        if not matches_worker(witness):
            return False
        for process in members.values():
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(list(members.values()), timeout=grace)
        for process in alive:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(alive, timeout=2)
    except (PermissionError, psutil.AccessDenied, psutil.NoSuchProcess):
        return False
    return process_state(witness) == 'absent' and group_empty(witness['pgid'])


def confirm_end(directory, identity=None, *, clean_orphan=False):
    directory = Path(directory)
    identity = identity or read_record(directory / 'identity.json')
    status = read_record(directory / 'status.json') or {}
    if process_state(identity) != 'absent':
        return False
    tree = process_tree(directory, identity)
    if tree is False:
        return False
    if tree is not None:
        if clean_orphan and not stop_observed_processes(tree['members']):
            return False
        if any(process_state(member) != 'absent' for member in tree['members']):
            return False
    witness = read_record(directory / 'worker-identity.json')
    if witness is None and status.get('worker_pid') and status.get('worker_started_at'):
        # Older supervisors persisted only PID/time. These can prove absence,
        # but are never sufficient authority to terminate a live process.
        witness = {'pid': status['worker_pid'], 'started_at': status['worker_started_at'],
                   'pgid': status['worker_pid']}
        if 'worker_kernel_started_at' in status:
            witness['kernel_started_at'] = status['worker_kernel_started_at']
    if witness:
        if clean_orphan and process_state(witness) == 'alive':
            stop_orphan(witness)
        if process_state(witness) != 'absent' or not group_empty(witness.get('pgid')):
            return False
    elif not status.get('exit_confirmed'):
        # No worker witness: a crash in the launch window is not proof of END.
        return False
    journal = read_record(directory / 'docker-ownership.json')
    if clean_orphan and journal and not journal.get('end_confirmed') and {'endpoint','engine_id','name','labels'}<=set(journal):
        from .task_docker import cleanup,DockerSourceError
        try:
            cleanup(directory/'docker-ownership.json')
            journal=read_record(directory/'docker-ownership.json')
        except (OSError,ValueError,DockerSourceError):
            return False
    if (directory / 'docker-ownership.json').exists() and (journal is None or not journal.get('end_confirmed')):
        return False
    if not status.get('exit_confirmed'):
        status.update(exit_confirmed=True, exit_confirmed_by='os_scan',
                      end_confirmed_at=time.time(), state='interrupted')
        status.setdefault('events', []).append({'phase': 'recovery', 'message': 'END confirmed by OS scan.'})
        write_json(directory / 'status.json', status)
    return True


def stop_grace(configuration=None, backend=None, *, task=False):
    """A bounded grace for native cancellation, never an END assumption."""
    if task:
        return 10
    return 20 if backend == 'CPU' or (configuration or {}).get('run_on') == 'cpu' else 8
