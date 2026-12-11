"""Fixed own guest readback when its Engine HTTP endpoint has failed.

Only observation: never invokes Engine, starts/stops a service or changes files.
The existing preparation control fence owns SSH/IO and canonical accounting.
"""

import json
from .sandbox_adapter12 import BackendError

REMOTE = """import json,sys,subprocess,os,re
from pathlib import Path
g=sys.argv[1];assert re.fullmatch(r'prep(?:81[a-z0-9-]{1,32}|82[abc]|83[ab])',g)
p=Path('/run/splime81')/g
def load(n,cap):
 b=(p/n).read_bytes();assert len(b)<=cap;return json.loads(b)
c=load('config.json',16384)
try:s=load('state.json',65536)
except FileNotFoundError:s={'observation':'absent_before_arm','end_proof':False}
out={'config':c,'state':s,'counters':{}}
for n in ['cgroup.events','cgroup.procs','pids.current','pids.max','pids.events','pids.events.local','memory.current','memory.events','cpu.stat']:
 try:
  b=(Path(c['cgroup'])/n).read_bytes();assert len(b)<=4096;out['counters'][n]=b.decode()
 except OSError as e:out['counters'][n]={'error':type(e).__name__,'errno':e.errno,'end_proof':False}
ep=Path('/sys/fs/cgroup')/c['engine_unit']['ControlGroup'].lstrip('/')
fd=None;cf=None;primary=None
try:
 fd=os.open(ep,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 st=os.fstat(fd);assert {'dev':st.st_dev,'ino':st.st_ino}==c['engine_cgroup_identity']
 out['Engine_counters']={}
 for n in ['cgroup.events','cgroup.procs','pids.current','pids.max','pids.events','pids.events.local','memory.current','memory.max','memory.events','cpu.stat']:
  try:
   cf=os.open(n,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd);b=os.read(cf,4097);assert len(b)<=4096;out['Engine_counters'][n]=b.decode()
  except OSError as e:out['Engine_counters'][n]={'error':type(e).__name__,'errno':e.errno,'end_proof':False}
  finally:
   if cf is not None:
    closing=cf;cf=None
    try:os.close(closing)
    except BaseException as e:
     out.setdefault('cleanup_errors',[]).append({'phase':'Engine_counter_close','error':type(e).__name__,'errno':getattr(e,'errno',None)})
except BaseException as e:primary=e;raise
finally:
 if fd is not None:
  try:os.close(fd)
  except BaseException as e:out.setdefault('cleanup_errors',[]).append({'phase':'Engine_cgroup_close','error':type(e).__name__,'errno':getattr(e,'errno',None)})
 if out.get('cleanup_errors'):
  if primary is not None:primary.add_note('independent_cleanup_errors='+json.dumps(out['cleanup_errors']))
  else:raise RuntimeError('independent_cleanup_errors='+json.dumps(out['cleanup_errors']))
if g in {'prep82a','prep82b','prep82c','prep83a','prep83b'}:
 sys.path.insert(0,str(Path('/opt/splime-inputs')/g/'inputs'))
 from qualification_profile82 import hierarchy
 out['runtime_hierarchy82']={'Engine':hierarchy(ep),'candidate':hierarchy(Path(c['cgroup'])),'watchdog':hierarchy(Path(c['runtime_hierarchy82']['watchdog'][0]['path']))}
for label,args in [('watchdog_journal',['/usr/bin/journalctl','--no-pager','--output=short-monotonic','-n','20','-u','splime-watchdog81-'+g+'.service']),('Engine_journal',['/usr/bin/journalctl','--no-pager','--output=short-monotonic','-n','35','-u','splime73-'+g+'.service']),('Engine_unit',['/usr/bin/systemctl','show','splime73-'+g,'--property=MainPID,ActiveState,InvocationID,ControlGroup'])]:
 r=subprocess.run(args,capture_output=True,timeout=3);assert r.returncode==0 and len(r.stdout)<=16384;out[label]=r.stdout.decode()
b=json.dumps(out);assert len(b.encode())<=60000;print(b)
"""


def command(d):
    return d.backend.ssh(d, ["sudo", "-n", "/usr/bin/python3", "-c", REMOTE, d.plan["generation"]])


def own_children(d, c):
    from spl.daemon.host_nested81 import proof

    keys = set()
    for row in c.execute(
        "SELECT * FROM allocations WHERE state IN('reserved','preparing','starting','active','quarantined','draining')"
    ):
        meta = json.loads(row["consumer"] or "{}")
        b = meta.get("infrastructure12") or {}
        if b.get("keys") != d.binding["keys"]:
            continue
        relation = proof(d.host, c, row)
        if (
            relation is None
            or b.get("allocations") != d.binding["allocations"]
            or b.get("generation") != d.plan["generation"]
        ):
            raise BackendError("qualification81_read_foreign_child")
        keys.add(row["key"])
    if len(keys) > 1:
        raise BackendError("qualification81_read_multiple_children")
    return keys
