"""Finite guest-only Engine start/rootfs import. No candidate Core execution."""
import os,sys,json,hashlib,stat,shutil,tarfile,subprocess,time
from pathlib import Path
# This sibling is a pinned trusted script, explicitly invoked with system Python.
sys.path.insert(0,str(Path(__file__).resolve().parent))
from guest_prepare73 import load,receipt,command

def engine_start(root,g,pd):
    base=Path('/opt/splime73');bin=base/'deps/usr/bin';runtime=Path('/run/splime73');runtime.mkdir(mode=0o700)
    # Explicit private daemon only. No extracted service/maintainer autostart.
    config=json.loads((root/'inputs/daemon.json').read_text())
    assert config['hosts']==['unix:///run/splime73/engine.sock'] and config['data-root']=='/opt/splime73/docker-data'
    configfile=base/'daemon.json';configfile.write_text(json.dumps(config));configfile.chmod(0o600)
    argv=['/usr/bin/systemd-run','--unit=splime73-'+g,'--collect','--property=Type=exec','--property=KillMode=control-group','--property=MemoryMax=1536M','--property=TasksMax=32','--setenv=PATH='+str(bin)+':/usr/sbin:/usr/bin:/sbin:/bin',str(bin/'dockerd'),'--config-file',str(configfile)]
    command(argv)
    # Do not claim readiness from systemd exit. API readback must subsequently
    # prove version/ID and own unit PID/cgroup, using the exact private socket.
    deadline=time.monotonic()+20
    while not (runtime/'engine.sock').exists():
        assert time.monotonic()<deadline,'engine_socket_not_ready';time.sleep(.1)
    daemon=engine_info(base)
    unit=command(['/usr/bin/systemctl','show','splime73-'+g,'-p','MainPID','-p','InvocationID','-p','ControlGroup'])
    fields=dict(line.split('=',1) for line in unit.strip().splitlines())
    assert int(fields['MainPID'])>1 and fields['InvocationID'] and fields['ControlGroup'].endswith('splime73-'+g+'.service')
    receipt(root,'start_engine',g,pd,daemon=daemon,unit=fields,qualified=False)

def engine_info(base):
    docker=base/'deps/usr/bin/docker';env=dict(PATH='/usr/bin:/bin',LANG='C',DOCKER_CONFIG=str(base/'docker-client'),DOCKER_API_VERSION='1.47')
    raw=command([str(docker),'--host','unix:///run/splime73/engine.sock','version','--format','{{json .Server}}'],env=env);v=json.loads(raw)
    assert v['Version']=='27.5.1' and v['ApiVersion']=='1.47'
    info=json.loads(command([str(docker),'--host','unix:///run/splime73/engine.sock','info','--format','{{json .}}'],env=env))
    assert info['ID'] and info['DockerRootDir']=='/opt/splime73/docker-data'
    return dict(id=info['ID'],version=v['Version'],api=v['ApiVersion'],root=info['DockerRootDir'])

def materialize(root,g,pd):
    base=Path('/opt/splime73');image=base/'rootfs';image.mkdir(mode=0o755)
    # Closed trusted-rootfs public OS closure. Never copy /home,/root,/run,
    # credentials, SSH keys, own control socket or user candidate source.
    (image/'opt').mkdir(exist_ok=True)
    shutil.copytree(base/'python-distribution/python',image/'opt/python',symlinks=False)
    shutil.copytree(base/'venv',image/'opt/venv',symlinks=False)
    # Minimal public OS dynamic closure for the pinned trusted Python/SDK ELF
    # objects only. ldd is Ubuntu's pinned libc-bin tool; no candidate code enters.
    needed=set()
    for tree in (base/'python-distribution/python',base/'venv'):
        for file in tree.rglob('*'):
            if not file.is_file():continue
            with file.open('rb') as f:
                header=f.read(64)
                if header[:4]!=b'\x7fELF':continue
                assert len(header)==64 and header[4:6]==b'\x02\x01' and int.from_bytes(header[18:20],'little')==183
                kind=int.from_bytes(header[16:18],'little')
                if kind==1:continue # ET_REL build objects are not runtime DSOs
                assert kind in {2,3}
                offset=int.from_bytes(header[32:40],'little');size=int.from_bytes(header[54:56],'little');count=int.from_bytes(header[56:58],'little');assert size==56 and count<=1024
                f.seek(offset);ph=f.read(size*count);assert len(ph)==size*count
                if not any(int.from_bytes(ph[i:i+4],'little')==2 for i in range(0,len(ph),size)):continue # no PT_DYNAMIC, no dynamic closure
            text=command(['/usr/bin/ldd',str(file)])
            assert 'not found'not in text
            import re
            needed.update(re.findall(r'(/(?:usr/)?lib(?:64)?/[^\s()]+)',text))
    for name in sorted(needed):
        source=Path(name);resolved=source.resolve();assert str(resolved).startswith('/usr/lib/') or str(resolved).startswith('/lib/')
        assert source.is_file() and source.stat().st_uid==0
        destination=image/name.lstrip('/');destination.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,destination)
    # Relocated venv's pyvenv.cfg points to guest distribution path. Use base
    # standalone interpreter + explicit site-packages instead of that venv exe.
    (image/'work').mkdir(mode=0o777);(image/'tmp').mkdir(mode=0o1777);(image/'etc').mkdir(exist_ok=True)
    (image/'etc/passwd').write_text('sandbox:x:65532:65532::/work:/sbin/nologin\n');(image/'etc/group').write_text('sandbox:x:65532:\n')
    assert sum(p.stat().st_size for p in image.rglob('*') if p.is_file())<=3<<30
    inventory={str(p.relative_to(image)):dict(sha256=hashlib.sha256(p.read_bytes()).hexdigest(),bytes=p.stat().st_size,mode=stat.S_IMODE(p.stat().st_mode),uid=p.stat().st_uid,gid=p.stat().st_gid) for p in image.rglob('*') if p.is_file()}
    manifest=base/'rootfs-manifest.json';manifest.write_text(json.dumps(inventory,sort_keys=True))
    archive=base/'rootfs.tar'
    with tarfile.open(archive,'w') as t:
        for p in sorted(image.rglob('*')):t.add(p,arcname=str(p.relative_to(image)),recursive=False)
    assert archive.stat().st_size<=3<<30
    docker=base/'deps/usr/bin/docker';env=dict(PATH='/usr/bin:/bin',LANG='C',DOCKER_CONFIG=str(base/'docker-client'),DOCKER_API_VERSION='1.47')
    tag='splime-preparation73:'+g
    # image import requires no Buildx/Compose/build context/pull/base image.
    result=command([str(docker),'--host','unix:///run/splime73/engine.sock','image','import','--change','USER 65532:65532','--change','WORKDIR /work','--change','ENV PATH=/opt/python/bin:/usr/bin:/bin','--change','ENV PYTHONPATH=/opt/venv/lib/python3.13/site-packages','--change','ENTRYPOINT ["/opt/python/bin/python3.13", "-m", "spl.personal.sandbox_guest12"]',str(archive),tag],env=env)
    digest=command([str(docker),'--host','unix:///run/splime73/engine.sock','image','inspect','--format','{{.Id}}',tag],env=env).strip();assert digest.startswith('sha256:') and len(digest)==71
    volume='splime-input73-'+g;empty=hashlib.sha256(b'[]').hexdigest()
    command([str(docker),'--host','unix:///run/splime73/engine.sock','volume','create','--driver','local','--label','splime.preparation73='+pd,'--label','splime.input_manifest='+empty,volume],env=env)
    v=json.loads(command([str(docker),'--host','unix:///run/splime73/engine.sock','volume','inspect',volume],env=env))[0]
    assert v['Driver']=='local' and not v.get('Options') and v['Labels']['splime.preparation73']==pd
    receipt(root,'materialize_image',g,pd,rootfs_manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),rootfs_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),image_digest=digest,tag=tag,input_volume=volume,input_manifest_sha256=empty,input_contents='empty trusted preparation only; no Core',daemon=engine_info(base),qualified=False)

if __name__=='__main__':
    step,g,pd=sys.argv[1:];assert step in {'start_engine','materialize_image'}
    root,plan,lock=load(step,g,pd)
    if step=='start_engine':engine_start(root,g,pd)
    else:materialize(root,g,pd)
