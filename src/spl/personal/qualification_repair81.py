"""Fixed same-VM derived bootstrap after positive old Engine/child end.

No new artifacts, VM or preparation Task. Keep Init=True, immutable original
recipe and archived old root state. The derived config/profile gets new pins.
"""

import hashlib
from .qualification_end81 import REMOTE as END

INIT = dict(
    path="/opt/splime73/deps/usr/libexec/docker/docker-init",
    bytes=604336,
    sha256="0ee8f50ef9acd7e0c8b03f0619c87b21c8162878064c4ea92497e5ff0fb7f76b",
)
BODY = """import os,sys,json,hashlib,subprocess,time,socket,stat,select,io,contextlib,grp,pwd,re
from pathlib import Path
g=sys.argv[1];pd=sys.argv[2];new_generation=sys.argv[3];assert g=='prep81e'
root=Path('/opt/splime-inputs')/g;runtime=Path('/run/splime81')/g
def run(argv):
 r=subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,timeout=8,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8'});assert r.returncode==0,(argv[:2],r.stderr.decode()[:2048]);assert len(r.stdout)<=32768;return r.stdout.decode().strip()
assert old['scope']=='READ_ONLY_ROOT_DESCRIPTOR_END81' and old['end_proof']['Engine_end']['pidfd_ended'] and old['end_proof']['Engine_end']['descendants_ended']
c=old['config'];assert c['generation']==g and c['plan_digest']==pd
assert re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',new_generation)and new_generation!=c['profile_generation']
record=runtime/'repair81-v1.json';assert not record.exists()
init=Path(INIT['path']);st=init.lstat();b=init.read_bytes();assert stat.S_ISREG(st.st_mode)and not init.is_symlink()and st.st_uid==0 and len(b)==INIT['bytes']and hashlib.sha256(b).hexdigest()==INIT['sha256']
init_version=run([str(init),'--version'])
plan_bytes=(root/'plan.json').read_bytes();assert hashlib.sha256(plan_bytes).hexdigest()==pd;plan=json.loads(plan_bytes);assert plan['generation']==g;pin=plan['inputs']['daemon.json'];raw=(root/'inputs/daemon.json').read_bytes();assert len(raw)==pin['bytes']and hashlib.sha256(raw).hexdigest()==pin['sha256']
control=pwd.getpwnam('splime73');assert control.pw_uid==1000
original=json.loads(raw);actual=json.loads(Path('/opt/splime73/daemon.json').read_bytes());assert actual==dict(original,group=grp.getgrgid(control.pw_gid).gr_name)
config=dict(actual,**{'init-path':str(init)});configpath=Path('/opt/splime73/daemon-repair81-v1.json');assert not configpath.exists()
def write_new(p,value):
 data=json.dumps(value,sort_keys=True,separators=(',',':')).encode();fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 with os.fdopen(fd,'wb')as f:f.write(data);f.flush();os.fsync(f.fileno())
intent={'kind':'SAME_VM_INIT_PATH_REPAIR81','preparation_generation':g,'old_config_digest':digest(c),'old_state_digest':digest(old['state']),'old_end_digest':digest(old['end_proof']),'new_profile_generation':new_generation,'init':INIT,'init_version':init_version,'runtime_config':config,'original_plan_digest':pd}
write_new(record,intent);write_new(configpath,config)
run(['/opt/splime73/deps/usr/bin/dockerd','--validate','--config-file',str(configpath)])
# End the old root creator under its own exact systemd unit before replacement.
u=old['end_proof']['kernel_end_evidence']['root_watchdog_unit'];pid=int(u['MainPID']);old_socket=runtime/'watchdog.sock';old_socket_stat=old_socket.lstat();assert stat.S_ISSOCK(old_socket_stat.st_mode)and old_socket_stat.st_uid==1000 and stat.S_IMODE(old_socket_stat.st_mode)==0o600
pidfd=os.pidfd_open(pid)
try:
 assert Path('/proc',str(pid),'stat').read_text().rsplit(')',1)[1].split()[19]==old['end_proof']['kernel_end_evidence']['root_watchdog_birth']
 now_unit=dict(line.split('=',1)for line in run(['/usr/bin/systemctl','show','splime-watchdog81-'+g+'.service','--property=MainPID,ActiveState,InvocationID,ControlGroup,KillMode']).splitlines());assert all(now_unit[k]==v for k,v in u.items())and now_unit['KillMode']=='control-group'
 run(['/usr/bin/systemctl','stop','splime-watchdog81-'+g+'.service']);poll=select.poll();poll.register(pidfd,select.POLLIN);assert poll.poll(3000)
 props=run(['/usr/bin/systemctl','show','splime-watchdog81-'+g+'.service','--property=MainPID,ActiveState,KillMode']);assert 'MainPID=0'in props and 'ActiveState=inactive'in props and 'KillMode=control-group'in props
finally:os.close(pidfd)
now=old_socket.lstat();assert (now.st_dev,now.st_ino)==(old_socket_stat.st_dev,old_socket_stat.st_ino);old_socket.unlink()
for n in ['state.json','config.json']:
 p=runtime/n;out=runtime/(n+'.closed-01');assert not out.exists();os.rename(p,out)
base=Path('/opt/splime73');bindir=base/'deps/usr/bin'
run(['/usr/bin/systemd-run','--unit=splime73-'+g,'--collect','--property=Type=exec','--property=KillMode=control-group','--property=MemoryMax=1536M','--property=TasksMax=32','--setenv=PATH='+str(bindir)+':/usr/sbin:/usr/bin:/sbin:/bin',str(bindir/'dockerd'),'--config-file',str(configpath)])
from http.client import HTTPConnection
def engine(path):
 x=HTTPConnection('localhost',timeout=2);response=None;primary=None
 try:
  x.sock=socket.socket(socket.AF_UNIX);x.sock.settimeout(2);x.sock.connect('/run/splime73/engine.sock');x.request('GET','/v1.47'+path,headers={'Connection':'close'});response=x.getresponse();b=response.read(65537);assert response.status==200 and len(b)<=65536;return json.loads(b)
 except BaseException as e:primary=e;raise
 finally:
  errors=[]
  for obj in (response,x):
   if obj is None:continue
   try:obj.close()
   except BaseException as e:errors.append({'phase':'derived_Engine_HTTP_close','error':type(e).__name__,'errno':getattr(e,'errno',None)})
  if errors:
   if primary is not None:primary.add_note('independent_cleanup_errors='+json.dumps(errors))
   else:raise RuntimeError('independent_cleanup_errors='+json.dumps(errors))
until=time.monotonic()+15
while True:
 try:info=engine('/info');break
 except (OSError,AssertionError):
  assert time.monotonic()<until;time.sleep(.1)
socketpath=Path('/run/splime73/engine.sock');os.chown(socketpath,0,control.pw_gid);socketpath.chmod(0o660)
assert info['ServerVersion']=='27.5.1'and info['DockerRootDir']=='/opt/splime73/docker-data'
image=engine('/images/'+c['image']+'/json');assert image['Id']==c['image']
vol=engine('/volumes/'+c['input_volume']);assert vol['Name']==c['input_volume'] and vol['Labels']=={'splime.q12.manifest':c['manifest_digest'],'splime.q12.preparation':pd}
unit=dict(line.split('=',1)for line in run(['/usr/bin/systemctl','show','splime73-'+g,'--property=MainPID,InvocationID,ControlGroup']).splitlines());assert int(unit['MainPID'])>1 and unit['InvocationID']!=c['engine_unit']['InvocationID']
p=Path('/proc')/unit['MainPID'];process={'start_ticks':(p/'stat').read_text().rsplit(')',1)[1].split()[19],'exe':os.readlink(p/'exe'),'argv':(p/'cmdline').read_bytes().decode().strip('\\0').split('\\0')};assert process['exe']==str(bindir/'dockerd')and process['argv']==[str(bindir/'dockerd'),'--config-file',str(configpath)]
cg=Path('/sys/fs/cgroup'+unit['ControlGroup']);assert (p/'cgroup').read_text().strip()=='0::'+unit['ControlGroup'];new=dict(c,profile_generation=new_generation,daemon_id=info['ID'],engine_unit=unit,engine_process=process,engine_cgroup_identity={'dev':cg.stat().st_dev,'ino':cg.stat().st_ino},repair81=intent)
assert new['engine_cgroup_identity']!=c['engine_cgroup_identity']and Path(c['cgroup'],'cgroup.procs').read_text()==''and 'populated 0'in Path(c['cgroup'],'cgroup.events').read_text()
prior_container=engine('/containers/'+old['state']['container_id']+'/json');assert prior_container['Id']==old['state']['container_id']and prior_container['State']['Running']is False and prior_container['State']['Pid']==0 and prior_container['HostConfig']['RestartPolicy']['Name']in{'','no'}
write_new(runtime/'config.json',new)
run(['/usr/bin/systemctl','start','splime-watchdog81-'+g+'.service'])
until=time.monotonic()+4
while not (runtime/'watchdog.sock').exists():assert time.monotonic()<until;time.sleep(.05)
sock=runtime/'watchdog.sock';st=sock.lstat();assert stat.S_ISSOCK(st.st_mode)and st.st_uid==1000 and stat.S_IMODE(st.st_mode)==0o600
tcp=socket.create_connection(('10.77.81.1',5381),timeout=2)
try:tcp.sendall(b'own-canary81');assert tcp.recv(64)==b'canary81'
finally:tcp.close()
udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);udp.settimeout(2)
try:udp.sendto(b'own-canary81',('10.77.81.1',5381));assert udp.recv(64)==b'canary81'
finally:udp.close()
props=run(['/usr/bin/systemctl','show','splime-watchdog81-'+g+'.service','--property=MainPID,ControlGroup,ActiveState,MemoryMax,TasksMax']);assert 'ActiveState=active'in props
print(json.dumps({'config':new,'repair81':intent,'image':image,'watchdog':props,'source_sha256':new['source_sha256'],'ready':False,'scope':'SAME_VM_DERIVED_BOOTSTRAP81'}))
"""
# Re-evaluate the exact previous positive descriptor proof immediately before any
# new effect. Both programs are fixed trusted source, never candidate Core text.
REMOTE = (
    "import io,contextlib,json\n"
    + "capture=io.StringIO()\nwith contextlib.redirect_stdout(capture):\n exec("
    + repr(END)
    + ",globals())\nold=json.loads(capture.getvalue())\nINIT="
    + repr(INIT)
    + "\ndigest=lambda v:__import__('hashlib').sha256(json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()\n"
    + BODY
)
SOURCE_SHA256 = hashlib.sha256(REMOTE.encode()).hexdigest()
# Fixed reviewed source, encoded only to fit the existing native argv witness
# limit. No caller code is accepted and the physical command pins these bytes.
import base64
import zlib

COMMAND_SOURCE = (
    "exec(__import__('zlib').decompress(__import__('base64').b64decode("
    + repr(base64.b64encode(zlib.compress(REMOTE.encode(), 9)).decode())
    + ")))"
)

# Reconcile the addressed new generation after a lost/failed final readback.
# No service start, file mutation, container create, arm or GO.
READ_REMOTE = (
    """import os,sys,json,hashlib,subprocess,time,socket,stat
from pathlib import Path
g,pd,new_generation=sys.argv[1:];assert g=='prep81e'
runtime=Path('/run/splime81')/g;c=json.loads((runtime/'config.json').read_bytes());intent=json.loads((runtime/'repair81-v1.json').read_bytes())
assert c['generation']==g and c['plan_digest']==pd and c['profile_generation']==new_generation and c['repair81']==intent and intent['init']==INIT and intent['original_plan_digest']==pd and intent['new_profile_generation']==new_generation
assert json.loads(Path('/opt/splime73/daemon-repair81-v1.json').read_bytes())==intent['runtime_config']
assert not(runtime/'state.json').exists()
assert Path('/proc/sys/kernel/random/boot_id').read_text().strip()==c['boot_id']
assert Path(c['cgroup'],'cgroup.procs').read_text()==''and 'populated 0'in Path(c['cgroup'],'cgroup.events').read_text()
source=Path('/opt/splime-inputs')/g/'inputs/guest_bootstrap81.py';assert hashlib.sha256(source.read_bytes()).hexdigest()==c['source_sha256']
def props(unit):
 r=subprocess.run(['/usr/bin/systemctl','show',unit,'--property=MainPID,ActiveState,InvocationID,ControlGroup'],capture_output=True,timeout=3);assert r.returncode==0;return dict(x.split('=',1)for x in r.stdout.decode().splitlines())
u=props('splime73-'+g);assert u['ActiveState']=='active'and all(u[k]==v for k,v in c['engine_unit'].items())
p=Path('/proc')/u['MainPID'];assert(p/'stat').read_text().rsplit(')',1)[1].split()[19]==c['engine_process']['start_ticks']and os.readlink(p/'exe')==c['engine_process']['exe']
assert(p/'cmdline').read_bytes().decode().strip('\\0').split('\\0')==c['engine_process']['argv']
w=props('splime-watchdog81-'+g+'.service');assert w['ActiveState']=='active'and int(w['MainPID'])>1
p=Path('/proc')/w['MainPID'];wd_birth=(p/'stat').read_text().rsplit(')',1)[1].split()[19];assert p.stat().st_uid==0
sock=runtime/'watchdog.sock';ss=sock.lstat();assert stat.S_ISSOCK(ss.st_mode)and ss.st_uid==1000 and stat.S_IMODE(ss.st_mode)==0o600
assert(p/'cmdline').read_bytes().split(b'\\0')[:-1]==[b'/usr/bin/python3',str(source).encode(),b'serve',g.encode()]
"""
    + BODY[BODY.index("from http.client import HTTPConnection") : BODY.index("until=time.monotonic()+15")]
    + """
info=engine('/info');assert info['ID']==c['daemon_id']and info['ServerVersion']=='27.5.1'
image=engine('/images/'+c['image']+'/json');assert image['Id']==c['image']
new=c
"""
    + BODY[
        BODY.index("tcp=socket.create_connection") : BODY.index(
            "props=run(", BODY.index("tcp=socket.create_connection")
        )
    ]
    + """
assert props('splime-watchdog81-'+g+'.service')==w and props('splime73-'+g)==u and (p/'stat').read_text().rsplit(')',1)[1].split()[19]==wd_birth and (sock.lstat().st_dev,sock.lstat().st_ino)==(ss.st_dev,ss.st_ino)
print(json.dumps({'config':c,'repair81':intent,'image':image,'watchdog':w,'source_sha256':c['source_sha256'],'ready':False,'scope':'SAME_VM_DERIVED_BOOTSTRAP81','readback_only81':True}))
"""
)
READ_SOURCE = "INIT=" + repr(INIT) + "\n" + READ_REMOTE

BODY2 = (
    BODY.replace("repair81-v1.json", "repair81-v2.json")
    .replace("daemon-repair81-v1.json", "daemon-repair81-v2.json")
    .replace(".closed-01", ".closed-02")
    .replace("'kind':'SAME_VM_INIT_PATH_REPAIR81'", "'kind':'SAME_VM_INIT_PATH_REPAIR81','repair_revision':2")
)
REMOTE2 = REMOTE[: -len(BODY)] + BODY2
SOURCE_SHA256_2 = hashlib.sha256(REMOTE2.encode()).hexdigest()
COMMAND_SOURCE2 = (
    "exec(__import__('zlib').decompress(__import__('base64').b64decode("
    + repr(base64.b64encode(zlib.compress(REMOTE2.encode(), 9)).decode())
    + ")))"
)
