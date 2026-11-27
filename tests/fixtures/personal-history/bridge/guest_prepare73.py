"""Trusted guest-only offline preparation. Never imported/executed on the Mac."""
import os,sys,platform,json,hashlib,subprocess,tarfile,shutil,stat,re,selectors,time,signal
from pathlib import Path,PurePosixPath

def checked(p,pin):
    st=p.lstat();assert stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==0 and st.st_mode&0o077==0 and st.st_size==pin['bytes']
    h=hashlib.sha256()
    with p.open('rb') as f:
        while b:=f.read(1<<20):h.update(b)
    assert h.hexdigest()==pin['sha256'];return p

def command(argv,*,timeout=100,env=None):
    # Bounded pipes/positive wait; no unbounded spool and no escaped daemon
    # termination claim. Own transient unit/cgroup is tracked separately.
    proc=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env or dict(PATH='/usr/bin:/bin',LANG='C',LC_ALL='C',PIP_NO_INDEX='1',PIP_DISABLE_PIP_VERSION_CHECK='1'),start_new_session=True)
    sel=None;data=bytearray();deadline=time.monotonic()+timeout;primary=None
    try:
        sel=selectors.DefaultSelector()
        for f in (proc.stdout,proc.stderr):os.set_blocking(f.fileno(),False);sel.register(f,selectors.EVENT_READ)
        while sel.get_map():
            assert time.monotonic()<deadline,'guest_command_deadline'
            for k,_ in sel.select(.05):
                b=os.read(k.fileobj.fileno(),min(4096,65537-len(data)))
                if not b:sel.unregister(k.fileobj)
                else:data.extend(b);assert len(data)<=65536,'guest_command_output_cap'
        assert proc.wait(timeout=max(.001,deadline-time.monotonic()))==0,data.decode(errors='replace')
    except BaseException as exc:
        primary=exc
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        proc.wait(timeout=2);raise
    finally:
        errors=[]
        for f in (proc.stdout,proc.stderr,sel):
            try:
                if f is not None:f.close()
            except BaseException as e:errors.append(type(e).__name__)
        if errors:
            if primary is not None:primary.cleanup_errors=tuple(getattr(primary,'cleanup_errors',()))+tuple(errors)
            else:raise RuntimeError('guest command close failures:'+','.join(errors))
    return data.decode()

def load(step,g,pd):
    assert platform.system()=='Linux' and platform.machine()=='aarch64' and os.geteuid()==0 and re.fullmatch('[A-Za-z0-9-]{1,64}',g) and re.fullmatch('[a-f0-9]{64}',pd)
    root=Path('/opt/splime-inputs')/g
    raw=(root/'plan.json').read_bytes();assert hashlib.sha256(raw).hexdigest()==pd;plan=json.loads(raw)
    assert plan['generation']==g
    for group in ('inputs','artifacts'):
        for name,pin in plan[group].items():
            if name not in {'lima.tar.gz','ubuntu.img'}:checked(root/group/name,pin)
    lock=json.loads((root/'inputs/GUEST_LOCK.json').read_text())
    for package,version in lock['ubuntu_required'].items():
        assert command(['/usr/bin/dpkg-query','-W','-f=${Version}',package]).strip()==version
    intent=root/'intents'/step
    # Existing intent/readback never reruns extraction/start/import.
    assert not intent.exists(),'unknown prior intent; explicit receipt observation required'
    with intent.open('x') as f:os.chmod(intent,0o600);f.write(pd);f.flush();os.fsync(f.fileno())
    return root,plan,lock

def receipt(root,step,g,pd,**outputs):
    result=dict(status='prepared',step=step,generation=g,plan_digest=pd,**outputs)
    p=root/'receipts'/(step+'.json')
    with p.open('x') as f:os.chmod(p,0o600);json.dump(result,f,sort_keys=True);f.flush();os.fsync(f.fileno())
    print(json.dumps(result));return result

def extract_python(archive,target):
    target.mkdir(mode=0o700)
    count=0
    with tarfile.open(archive,'r:gz') as t:
        # Python's data filter rejects absolute/escaping links/devices. Trusted
        # signed/pinned archive is still bounded before any extraction.
        for m in t:
            count+=m.size;assert count<=256<<20
            assert not PurePosixPath(m.name).is_absolute() and '..'not in PurePosixPath(m.name).parts
            t.extract(m,target,filter='data')
    assert (target/'python/bin/python3.13').is_file()

def prepare(step,g,pd):
    root,plan,lock=load(step,g,pd);base=Path('/opt/splime73');base.mkdir(mode=0o700,exist_ok=False);deps=base/'deps';deps.mkdir(mode=0o700)
    # Extraction ONLY: no dpkg -i/apt/maintainer scripts/service units installed.
    for name in ('docker-ce.deb','docker-ce-cli.deb','containerd.deb'):
        p=root/'artifacts'/name;expected=lock['deb'][name]
        assert command(['/usr/bin/dpkg-deb','-f',str(p),'Package']).strip()==expected['package']
        assert command(['/usr/bin/dpkg-deb','-f',str(p),'Version']).strip()==expected['version']
        assert command(['/usr/bin/dpkg-deb','-f',str(p),'Architecture']).strip()=='arm64'
        command(['/usr/bin/dpkg-deb','--extract',str(p),str(deps)])
    bindir=deps/'usr/bin';assert all((bindir/n).is_file() for n in ('docker','dockerd','containerd','containerd-shim-runc-v2','runc','ctr'))
    env=dict(PATH=str(bindir)+':/usr/bin:/bin',LANG='C',LC_ALL='C',DOCKER_CONFIG=str(base/'docker-client'))
    versions={n:command([str(bindir/n),'--version'],env=env).strip() for n in ('docker','dockerd','containerd','runc')}
    assert '27.5.1'in versions['docker'] and '27.5.1'in versions['dockerd'] and '1.7.25'in versions['containerd'] and '1.2.4'in versions['runc']
    extract_python(root/'artifacts/python.tar.gz',base/'python-distribution')
    py=base/'python-distribution/python/bin/python3.13';command([str(py),'-m','venv',str(base/'venv')])
    py=base/'venv/bin/python';wheels=root/'artifacts'
    command([str(py),'-m','pip','install','--no-index','--no-cache-dir','--require-hashes','--only-binary=:all:','--find-links',str(wheels),'-r',str(root/'inputs/requirements-linux-aarch64.lock')])
    recipe=json.loads((root/'inputs/recipe.json').read_text());name=recipe['sdk_wheel_filename'];assert re.fullmatch(r'splime-[A-Za-z0-9_.+-]+-py3-none-any.whl',name)
    sdk=base/name;shutil.copyfile(wheels/'sdk.whl',sdk);assert hashlib.sha256(sdk.read_bytes()).hexdigest()==plan['artifacts']['sdk.whl']['sha256']
    command([str(py),'-m','pip','install','--no-index','--no-cache-dir','--no-deps',str(sdk)])
    inventory={}
    for p in list(deps.rglob('*'))+list((base/'python-distribution').rglob('*'))+list((base/'venv').rglob('*')):
        if p.is_file():inventory[str(p.relative_to(base))]=hashlib.sha256(p.read_bytes()).hexdigest()
    (base/'prepared-inventory.json').write_text(json.dumps(inventory,sort_keys=True))
    receipt(root,step,g,pd,versions=versions,inventory_sha256=hashlib.sha256((base/'prepared-inventory.json').read_bytes()).hexdigest(),qualified=False)

if __name__=='__main__':
    step,g,pd=sys.argv[1:];assert step=='prepare_guest';prepare(step,g,pd)
