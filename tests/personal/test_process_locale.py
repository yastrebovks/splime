import os
from types import SimpleNamespace
import pytest
from spl.personal import dispatch_process as process
from spl.personal import launcher_ownership15 as owner
from spl.personal import deployment15
from spl.daemon import host_telemetry

DATES = [
    'Tue Nov 24 00:23:14 2026',
    'вторник, 24 ноября 2026 г. 00:23:14',
    'Di. 24 Nov. 00:23:14 2026',
    'mar. 24 nov. 00:23:14 2026',
]

def test_linux_listener_requires_exact_owned_socket_inode_and_loopback(tmp_path):
    process_dir = tmp_path / '42'
    (process_dir / 'fd').mkdir(parents=True)
    (process_dir / 'net').mkdir()
    (process_dir / 'fd/3').symlink_to('socket:[456]')
    table = process_dir / 'net/tcp'
    def row(address='0100007F:1234', state='0A', inode='456'):
        table.write_text('sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n' +
                         f'0: {address} 00000000:0000 {state} 0:0 0:0 0 10001 0 {inode}\n')
    row()
    assert process.linux_loopback_listener(42, 0x1234, proc_root=tmp_path)
    for change in [dict(inode='457'), dict(state='01'), dict(address='00000000:1234'), dict(address='0100007F:1235')]:
        row(**change)
        assert not process.linux_loopback_listener(42, 0x1234, proc_root=tmp_path)

@pytest.mark.parametrize('reader', [deployment15._vm_stat_memory, lambda: host_telemetry.command(['/usr/bin/vm_stat'])])
def test_parsed_memory_utility_forces_c_locale_in_child_only(reader, monkeypatch):
    monkeypatch.setenv('LANG', 'ru_RU.UTF-8');monkeypatch.delenv('LC_ALL', raising=False)
    def run(args, **kwargs):
        assert args == ['/usr/bin/vm_stat']
        assert kwargs['env']['LC_ALL'] == 'C'
        assert kwargs['env']['LANG'] == 'ru_RU.UTF-8'
        return SimpleNamespace(returncode=0, stdout=b'Mach Virtual Memory Statistics: (page size of 4096 bytes)\nPages free: 100.\nPages speculative: 20.\n')
    monkeypatch.setattr(deployment15.subprocess, 'run', run)
    assert reader() is not None
    assert 'LC_ALL' not in os.environ


def test_linux_memory_uses_only_explicit_available_memory_in_kernel_units():
    assert deployment15._meminfo_available('MemTotal: 200 kB\nMemAvailable: 123 kB\n') == 123 * 1024
    for raw in ['MemFree: 123 kB\n', 'MemAvailable: unknown kB\n', 'MemAvailable: 1 kB\nMemAvailable: 2 kB\n']:
        assert deployment15._meminfo_available(raw) is None
@pytest.mark.parametrize('date', DATES)
def test_ps_parser_normalizes_localized_historical_dates(date):
    value=owner.parse_snapshot(date+' 10 42 S /python -m worker nonce', 42)
    assert value == dict(pid=42,start=DATES[0],ppid=10,pgid=42,state='S',command='/python -m worker nonce')
    assert owner.same_start(value['start'],date)

@pytest.mark.parametrize('module',[process,owner])
def test_system_process_snapshot_forces_c_locale_in_child_only(module,monkeypatch):
    monkeypatch.setenv('LANG','ru_RU.UTF-8');monkeypatch.delenv('LC_ALL',raising=False)
    def run(args,**kwargs):
        assert kwargs['env']['LC_ALL']=='C'
        assert kwargs['env']['LANG']=='ru_RU.UTF-8'
        return SimpleNamespace(returncode=0,stdout=(DATES[0]+' 10 42 S /python -m worker nonce').encode())
    monkeypatch.setattr(module.subprocess,'run',run)
    assert module.snapshot(42)['start']==DATES[0]
    assert 'LC_ALL' not in os.environ

@pytest.mark.parametrize('date',DATES)
def test_existing_witness_keeps_ownership_when_locale_changes(date,monkeypatch):
    argv=['/python','-m','worker','nonce']
    current=dict(pid=42,ppid=10,pgid=42,state='S',start=DATES[0],command=' '.join(argv))
    witness={**current,'start':date,'boot':'boot','nonce':'nonce','argv_version':2,'argv':argv}
    monkeypatch.setattr(process,'snapshot',lambda pid:dict(current))
    monkeypatch.setattr(process,'native_argv',lambda pid:argv)
    monkeypatch.setattr(process,'boot_identity',lambda:'boot')
    assert process.alive(witness)
    assert witness['start']==date, 'Reading an old witness must not rewrite it'
    changed={**witness,'start':'Tue Nov 24 00:23:15 2026'}
    assert not process.alive(changed)


@pytest.mark.parametrize('locale',['ru_RU.UTF-8','C'])
def test_personal_public_cli_code_is_english_and_port_error_is_actionable(tmp_path,locale):
    import signal,socket,subprocess,sys,time,urllib.request,urllib.error
    home=tmp_path/'personal';env={**os.environ,'LANG':locale,'SPL_PERSONAL_HOST_ROOT':str(tmp_path/'host')}
    env.pop('LC_ALL',None)
    if locale=='C':env['LC_ALL']='C'
    rejected=subprocess.run([sys.executable,'-m','spl.personal.launcher','--home',str(home),'--port','0','serve'],env=env,capture_output=True,text=True,timeout=20)
    assert rejected.returncode==2
    assert '--port' in rejected.stderr and '1024' in rejected.stderr and '65535' in rejected.stderr
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    with (tmp_path/'serve.log').open('w+') as log:
        child=subprocess.Popen([sys.executable,'-m','spl.personal.launcher','--home',str(home),'--port',str(port),'serve'],env=env,stdout=log,stderr=log,start_new_session=True)
        try:
            deadline=time.monotonic()+20
            while True:
                assert child.poll() is None,'Personal stopped before HTTP readiness'
                try:
                    urllib.request.urlopen('http://127.0.0.1:'+str(port)+'/',timeout=1).close();break
                except (urllib.error.URLError,TimeoutError):
                    assert time.monotonic()<deadline
                    time.sleep(.03)
            result=subprocess.run([sys.executable,'-m','spl.personal.launcher','--home',str(home),'code'],env=env,capture_output=True,text=True,timeout=10)
            assert result.returncode==0
            assert 'One-time code (60 seconds)' in result.stdout
            assert not any('\u0400'<=c<='\u04ff' for c in result.stdout)
        finally:
            if child.poll() is None:os.killpg(child.pid,signal.SIGTERM)
            child.wait(timeout=10)
