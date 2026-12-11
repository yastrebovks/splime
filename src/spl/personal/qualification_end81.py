"""Read-only kernel proof from descriptors retained by the exact root watchdog.

The original pidfd is positive process-end authority even after systemd removes
its cgroup directory. A missing PID/path/socket alone is never an end proof.
"""

REMOTE = """import os,sys,json,stat,hashlib,subprocess
from pathlib import Path
g=sys.argv[1];assert g in {'prep81e','prep81f','prep81g','prep82a','prep82b','prep82c','prep83a','prep83b'}
p=Path('/run/splime81')/g;c=json.loads((p/'config.json').read_bytes());s=json.loads((p/'state.json').read_bytes())
assert Path('/proc/sys/kernel/random/boot_id').read_text().strip()==c['boot_id']
assert c['generation']==g and s['start_count']==1 and s['launch_closed']is True and s['Engine_end_intent']is True
def unit():
 r=subprocess.run(['/usr/bin/systemctl','show','splime-watchdog81-'+g+'.service','--property=MainPID,ActiveState,InvocationID,ControlGroup'],capture_output=True,timeout=3);assert r.returncode==0;return dict(x.split('=',1)for x in r.stdout.decode().splitlines())
u=unit();assert u['ActiveState']=='active' and int(u['MainPID'])>1
proc=Path('/proc')/u['MainPID'];birth=(proc/'stat').read_text().rsplit(')',1)[1].split()[19]
source=Path('/opt/splime-inputs')/g/'inputs/guest_bootstrap81.py'
assert hashlib.sha256(source.read_bytes()).hexdigest()==c['source_sha256']
assert (proc/'cmdline').read_bytes().split(b'\\0')[:-1]==[b'/usr/bin/python3',str(source).encode(),b'serve',g.encode()] and proc.stat().st_uid==0
fds=list((proc/'fd').iterdir());assert len(fds)<=64
anchors={};pidfds=[];held=[];primary=None
def ident(st):return {'dev':st.st_dev,'ino':st.st_ino}
try:
 for f in fds:
  try:link=os.readlink(f);st=f.stat()
  except FileNotFoundError:continue
  if link=='anon_inode:[pidfd]':
   info=(proc/'fdinfo'/f.name).read_text();fields=dict(x.split(':',1)for x in info.splitlines()if ':'in x)
   pidfds.append({'fd':int(f.name),'info':info,'positive_ended':fields.get('Pid','').strip()=='-1' and fields.get('NSpid','').strip()=='-1'})
  for role,pin in [('candidate',c['cgroup_identity']),('Engine',c['engine_cgroup_identity'])]:
   if stat.S_ISDIR(st.st_mode)and ident(st)==pin:
    assert role not in anchors;fd=os.open(f,os.O_RDONLY|os.O_DIRECTORY);held.append(fd);assert ident(os.fstat(fd))==pin
    out={'identity':pin,'kernel_link':os.readlink(f),'nlink':os.fstat(fd).st_nlink}
    try:
     def read(n):
      a=os.open(n,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
      try:return os.read(a,16384).decode().strip()
      finally:os.close(a)
     out.update(events=read('cgroup.events'),procs=read('cgroup.procs'));out['empty']='populated 0'in out['events']and out['procs']==''
    except OSError as e:
     expected=c['cgroup']if role=='candidate'else'/sys/fs/cgroup'+c['engine_unit']['ControlGroup']
     fields=dict(x.split(':',1)for x in Path('/proc/self/fdinfo',str(fd)).read_text().splitlines()if ':'in x);mount_id=fields['mnt_id'].strip()
     mounts=[line for line in Path('/proc/self/mountinfo').read_text().splitlines()if line.split()[0]==mount_id]
     cg2=len(mounts)==1 and mounts[0].split()[4]=='/sys/fs/cgroup'and mounts[0].split(' - ',1)[1].split()[0]=='cgroup2'
     out.update(read_errno=e.errno,descriptor_mount_id=mount_id,cgroup2_mount=cg2)
     # kernfs retains st_nlink=2 for removed cgroups. The positive kernel
     # unlink of this exact retained cgroup2 object is the authority here;
     # link count and absence of a pathname/PID are never substituted for it.
     out['empty']=e.errno in{2,19}and cg2 and out['kernel_link']==expected+' (deleted)';out['removed_anchor']=out['empty']
    anchors[role]=out
 proven=len(pidfds)==1 and pidfds[0]['positive_ended'] and set(anchors)=={'candidate','Engine'} and all(x['empty']for x in anchors.values())
 assert unit()==u and (proc/'stat').read_text().rsplit(')',1)[1].split()[19]==birth
 proof={'kind':'guest_cgroup_namespace_authority81','binding':s['binding'],'container_id':s['container_id'],'daemon_id':c['daemon_id'],'boot_id':c['boot_id'],'cgroup_identity':c['cgroup_identity'],'populated':0,'procs':[],'start_count':1,'watchdog_source':c['source_sha256'],'Engine_end':{'unit':c['engine_unit'],'process':c['engine_process'],'cgroup_identity':c['engine_cgroup_identity'],'pidfd_ended':True,'descendants_ended':True},'kernel_end_evidence':{'root_watchdog_unit':u,'root_watchdog_birth':birth,'pidfd':pidfds[0],'anchors':anchors},'stop_reason':'finite_owned_Engine_end'}
 if c.get('engine_profile82')is not None:proof['engine_profile82']=c['engine_profile82']
 print(json.dumps({'scope':'READ_ONLY_ROOT_DESCRIPTOR_END81'if proven else'READ_ONLY_ROOT_DESCRIPTOR_UNPROVEN81','config':c,'state':s,'end_proof':proof if proven else None,'observations':{'pidfds':pidfds,'anchors':anchors}}))
except BaseException as e:primary=e;raise
finally:
 errors=[]
 for fd in held:
  try:os.close(fd)
  except BaseException as e:errors.append({'phase':'retained_anchor_close','error':type(e).__name__,'errno':getattr(e,'errno',None)})
 if errors:
  if primary is not None:primary.add_note('independent_cleanup_errors='+json.dumps(errors))
  else:raise RuntimeError('independent_cleanup_errors='+json.dumps(errors))
"""


def command(d):
    return d.backend.ssh(d, ["sudo", "-n", "/usr/bin/python3", "-c", REMOTE, d.plan["generation"]])
