"""Real public CLI/HTTP golden paths. No product internals or response fixtures."""
from pathlib import Path
import contextlib
import http.cookiejar
import gzip
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import psutil
from threading import Event,Thread

ROOT = Path(__file__).resolve().parents[3]
PREFIX = '/personal/v1'


def operation():
    return str(uuid.uuid4())


class APIError(RuntimeError):
    def __init__(self, status, value):
        self.status, self.value = status, value
        super().__init__(f'HTTP {status}: {value.get("error", {}).get("message", "request failed")}')


def wait(read, predicate, *, seconds=30, message='Operation did not finish'):
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if predicate(value):
            return value
        assert time.monotonic() < deadline, message
        time.sleep(.05)


class Personal(contextlib.AbstractContextManager):
    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix='splime-golden-',delete=False)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'personal'
        self.owned_identities={}
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        self.env = dict(os.environ, SPL_PERSONAL_HOST_ROOT=str(self.root / 'host'),
                        PYTHONDONTWRITEBYTECODE='1', SPL_DAEMON_SECRET_BACKEND='file')
        try:
            self.start()
        except (AssertionError, APIError, OSError, subprocess.SubprocessError, KeyboardInterrupt, SystemExit):
            self.stop()
            self.assert_no_owned_processes()
            self.temp.cleanup()
            raise
        return self

    def start(self):
        self.log = (self.root / f'private-{time.time_ns()}.log').open('w')
        self.proc = subprocess.Popen([sys.executable, '-m', 'spl.personal.launcher',
            '--home', str(self.home), '--port', str(self.port), '--reserve-bytes', '0', 'serve'],
            env=self.env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + 30
        while True:
            assert self.proc.poll() is None, 'Personal exited during startup (private log retained until cleanup)'
            try:
                with urllib.request.urlopen(self.origin, timeout=1) as response:
                    installation = response.headers['X-SPL-Installation']
                    generation = response.headers['X-SPL-Generation']
                break
            except (urllib.error.URLError, TimeoutError):
                assert time.monotonic() < deadline, 'Personal startup timed out'
                time.sleep(.05)
        output = subprocess.check_output([sys.executable, '-m', 'spl.personal.launcher',
            '--home', str(self.home), 'code'], env=self.env, text=True, timeout=5)
        code = re.findall(r'\b[0-9]{8}\b', output)[-1]
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.headers = {'Origin': self.origin, 'Content-Type': 'application/json'}
        self.session = self.request('/bootstrap/exchange', {'code': code,
            'installation_id': installation, 'generation': generation})
        self.headers.update({'X-CSRF-Token': self.session['csrf'], 'X-SPL-Generation': generation})

    def request(self, path, body=None, *, method=None):
        req = urllib.request.Request(self.origin + PREFIX + path,
            data=None if body is None else json.dumps(body).encode(),
            headers=self.headers, method=method)
        try:
            with self.client.open(req, timeout=30) as response:
                return json.load(response)['data']
        except urllib.error.HTTPError as exc:
            raise APIError(exc.code, json.load(exc)) from None

    def setup(self):
        result = self.request('/python/environment', {'operation_id': operation()})
        assert result['state'] == 'ready', result
        return result

    def solution(self, source, *, filename='my_function.py', dependencies=None, provenance='owner'):
        saved = self.request('/python/solutions', {'operation_id': operation(), 'source': source,
            'filename': filename, 'entrypoint': None, 'name': None,
            'dependencies': dependencies or [], 'provenance': provenance})
        return saved

    def approve(self, saved):
        return self.request('/python/solutions/' + saved['id'] + '/approve',
                            {'operation_id': operation(), 'source_digest': saved['source_digest']})

    def run(self, saved, arguments, *, timeout=30, key=None):
        return self.request('/python/tasks', {'operation_id': key or operation(),
            'solution_id': saved['id'], 'arguments': arguments, 'timeout_seconds': timeout})

    def task(self, task):
        return self.request('/python/tasks/' + task['id'])

    def finish(self, task, state='succeeded', seconds=45):
        result = wait(lambda: self.task(task), lambda t: t['state'] in
            {'succeeded', 'failed', 'cancelled', 'timed_out', 'interrupted', 'unknown'}, seconds=seconds)
        assert result['state'] == state, result
        return result

    def owned_processes(self):
        # Match this scenario's private root (including detached supervisors),
        # then bind every descendant by PID + kernel creation time.
        result={}
        for p in psutil.process_iter(['pid','create_time','cmdline','status']):
            try:
                if p.info['status']!=psutil.STATUS_ZOMBIE and any(str(self.root) in a for a in (p.info['cmdline'] or [])):
                    for child in [p,*p.children(recursive=True)]:result[child.pid]=child.create_time()
            except (psutil.NoSuchProcess,psutil.AccessDenied):continue
        return result

    def assert_no_owned_processes(self):
        self.owned_identities.update(self.owned_processes());deadline=time.monotonic()+12
        while True:
            remaining=[]
            for pid,started in self.owned_identities.items():
                try:
                    p=psutil.Process(pid)
                    if p.create_time()==started and p.status()!=psutil.STATUS_ZOMBIE:remaining.append(pid)
                except psutil.NoSuchProcess:pass
            if not remaining:return
            assert time.monotonic()<deadline,'Scenario left exact owned processes: '+str(remaining)
            time.sleep(.05)

    def stop(self, *, crash=False):
        self.owned_identities.update(self.owned_processes())
        process=getattr(self,'proc',None)
        if process is not None and process.poll() is None:
            try:os.kill(process.pid, signal.SIGKILL if crash else signal.SIGTERM)
            except ProcessLookupError:pass
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:pass
                self.proc.wait(timeout=5)
        log=getattr(self,'log',None)
        if log:log.close()

    def __exit__(self, *args):
        if args and args[0] is not None:
            output = Path(os.environ.get('SPL_GOLDEN_EVIDENCE', ROOT / 'qa/evidence/runtime-r1'))
            output.mkdir(parents=True, exist_ok=True)
            diagnostics = {str(p.relative_to(self.home)): p.read_text(errors='replace')[:32768]
                           for p in (self.home / 'python/tasks').glob('*/supervisor.log')}
            with gzip.open(output / f'failure-jobs-{time.time_ns()}.json.gz', 'wt') as stream:
                json.dump(diagnostics, stream)
        self.stop()
        self.assert_no_owned_processes()
        self.temp.cleanup()


def main(number, check):
    started = time.monotonic()
    observed={};stop=Event()
    def monitor():
        while not stop.wait(.05):
            for process in psutil.Process().children(recursive=True):
                try:observed[process.pid]=process.create_time()
                except (psutil.NoSuchProcess,psutil.AccessDenied):pass
    watcher=Thread(target=monitor,daemon=True);watcher.start();failure=None
    try:
        check()
    except (AssertionError, APIError, OSError, subprocess.SubprocessError, KeyboardInterrupt, SystemExit) as exc:
        failure=exc
    finally:
        stop.set();watcher.join(2)
        deadline=time.monotonic()+12
        while True:
            remaining=[]
            for pid,birth in list(observed.items()):
                try:
                    p=psutil.Process(pid)
                    if p.create_time()==birth and p.status()!=psutil.STATUS_ZOMBIE:remaining.append(pid)
                except psutil.NoSuchProcess:pass
            if not remaining:break
            if time.monotonic()>=deadline:
                failure=AssertionError('Golden left exact owned processes: '+str(remaining));break
            time.sleep(.05)
    if failure is not None:
        # Never include private startup logs, cookies, codes or environment.
        message='Interrupted' if isinstance(failure,(KeyboardInterrupt,SystemExit)) else str(failure)[:900]
        frame=failure.__traceback__
        while frame is not None and frame.tb_next is not None:frame=frame.tb_next
        location=f' [{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}]' if frame is not None else ''
        print(f'GP{number} FAIL: {message}{location}',flush=True)
        raise SystemExit(130 if isinstance(failure,KeyboardInterrupt) else 1) from None
    print(f'GP{number} PASS ({time.monotonic() - started:.1f}s)', flush=True)
