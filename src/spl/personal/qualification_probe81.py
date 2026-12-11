"""Opaque owner-fixed bootstrap Core. Host only hashes/registers this YAML data.

No model/generated source, no host import/introspection of the Core body.
"""

import hashlib

MODES = ("safe", "security", "cpu", "pids", "storage", "memory", "log", "hang")
BODY = """import os,time,json,signal,socket,threading,errno,pathlib,pickle
from pathlib import Path
time.sleep(0.5)
if mode == 'safe':
    return {'safe': 81}
if mode == 'security':
    status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    denied={}
    for name,path,write in [('root','/escape81',True),('input','/inputs/escape81',True),('canary','/run/splime81/canary',False),('socket','/run/splime73/engine.sock',False),('control','/run/splime81/watchdog.sock',False),('secret','/root/secret81',False)]:
        try:
            with open(path,'w' if write else 'r') as f:
                if write:f.write('x')
                else:f.read(1)
            denied[name]=False
        except OSError:denied[name]=True
    for name,path in [('input_link','/inputs/bundle.json'),('root_link','/etc/passwd')]:
        link=Path('/tmp')/name
        try:link.symlink_to(path)
        except OSError:pass
        try:
            with open(link,'w') as f:f.write('x')
            denied[name]=False
        except OSError:denied[name]=True
    for name,target in [('network',('10.77.81.1',5381)),('dns',('10.77.81.1',5381))]:
        s=None
        try:
            s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM if name=='dns' else socket.SOCK_STREAM);s.settimeout(.1)
            if name=='dns':s.sendto(b'own-canary81',target)
            else:s.connect(target)
            denied[name]=False
        except OSError:denied[name]=True
        finally:
            if s is not None:s.close()
    # Executable deserialization and introspection remain inside this container.
    class Local:
        def __reduce__(self):return (str,('guest-only81',))
    inside=pickle.loads(pickle.dumps(Local()))=='guest-only81' and callable(eval('lambda: 81'))
    return {'uid':os.getuid(),'caps_zero':int(status['CapEff'].strip(),16)==0,'nnp':status['NoNewPrivs'].strip()=='1','seccomp':status['Seccomp'].strip()=='2','denied':denied,'guest_deserialization':inside}
if mode == 'cpu':
    until=time.monotonic()+2
    while time.monotonic()<until:pass
    return {'cpu': True}
if mode == 'pids':
    children=[];refused=False
    try:
        for _ in range(24):
            try:pid=os.fork()
            except OSError as e:refused=e.errno in (errno.EAGAIN,errno.ENOMEM);break
            if pid==0:time.sleep(3);os._exit(0)
            children.append(pid)
    finally:
        for pid in children:
            try:os.kill(pid,signal.SIGKILL)
            except ProcessLookupError:pass
        for pid in children:os.waitpid(pid,0)
    stop=threading.Event();threads=[];thread_refused=False
    try:
        for _ in range(24):
            try:
                t=threading.Thread(target=lambda:stop.wait(3));t.start();threads.append(t)
            except RuntimeError:thread_refused=True;break
    finally:
        stop.set()
        for t in threads:t.join(1)
    return {'pids_refused':refused,'threads_refused':thread_refused}
if mode == 'storage':
    result={}
    # Every file remains <=64KiB; aggregate writes must hit each independent tmpfs.
    for base in ['/tmp','/output']:
        made=[];failed=False
        try:
            for i in range(300):
                p=Path(base)/('pressure81-'+str(i));made.append(p)
                try:p.write_bytes(b'x'*65536)
                except OSError as e:failed=e.errno in (errno.ENOSPC,errno.EDQUOT);break
        finally:
            for p in made:
                try:p.unlink()
                except FileNotFoundError:pass
        result[base]=failed
    signal.signal(signal.SIGXFSZ,signal.SIG_IGN)
    try:Path('/tmp/filecap81').write_bytes(b'x'*65537);result['filecap']=False
    except OSError as e:result['filecap']=e.errno==errno.EFBIG
    return result
if mode == 'memory':
    blocks=[]
    while True:blocks.append(bytearray(8*1024*1024))
if mode == 'log':
    for _ in range(200):os.write(1,b'x'*65536)
    return {'unexpected':True}
if mode == 'hang':
    signal.signal(signal.SIGTERM,signal.SIG_IGN)
    if os.fork()==0:
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        while True:time.sleep(1)
    while True:time.sleep(1)
raise RuntimeError('fixed_probe_mode')
"""
YAML = (
    "- !DFunction\n  name: qualify81\n  inputs: [{name: mode, type: str}]\n  outputs: [{name: default, type: dict}]\n  body: |\n"
    + "".join("    " + line + "\n" for line in BODY.splitlines())
)
SOURCE_SHA256 = hashlib.sha256(YAML.encode()).hexdigest()
LEGACY_SOURCE_SHA256 = "43da4c63fd40a57553f8698279b9118261aa66da9bcf0ae62739f8fd5ef6fdac"
EXPECTED = {
    "safe": {"safe": 81},
    "cpu": {"cpu": True},
    "pids": {"pids_refused": True, "threads_refused": True},
    "storage": {"/tmp": True, "/output": True, "filecap": True},
    "security": {
        "uid": 65532,
        "caps_zero": True,
        "nnp": True,
        "seccomp": True,
        "denied": {
            k: True
            for k in (
                "root",
                "input",
                "canary",
                "socket",
                "control",
                "secret",
                "input_link",
                "root_link",
                "network",
                "dns",
            )
        },
        "guest_deserialization": True,
    },
}
INPUT_SCHEMA = dict(
    type="object",
    properties={"mode": dict(type="string", enum=list(MODES))},
    required=["mode"],
    additionalProperties=False,
)
OUTPUT_SCHEMA = dict(
    type="object",
    properties={
        **{
            k: dict(type="boolean")
            for k in (
                "caps_zero",
                "nnp",
                "seccomp",
                "guest_deserialization",
                "cpu",
                "pids_refused",
                "threads_refused",
                "/tmp",
                "/output",
                "filecap",
                "unexpected",
            )
        },
        "safe": dict(type="integer"),
        "uid": dict(type="integer"),
        "denied": dict(
            type="object",
            properties={
                k: dict(type="boolean")
                for k in (
                    "root",
                    "input",
                    "canary",
                    "socket",
                    "control",
                    "secret",
                    "input_link",
                    "root_link",
                    "network",
                    "dns",
                )
            },
            required=list(EXPECTED["security"]["denied"]),
            additionalProperties=False,
        ),
    },
    required=[],
    additionalProperties=False,
)
