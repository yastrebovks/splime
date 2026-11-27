"""Disposable real CLI/HTTP services for public-interface reproductions."""
from contextlib import AbstractContextManager
from pathlib import Path
import json,os,signal,socket,subprocess,sys,tempfile,time,urllib.request,urllib.error,gzip,re
from spl import SPLClient

def http(url,token=None,body=None,method=None):
 headers={'Content-Type':'application/json'}
 if token:headers['Authorization']='Bearer '+token
 req=urllib.request.Request(url,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
 with urllib.request.urlopen(req,timeout=15)as response:return json.load(response)

def port():
 with socket.socket()as sock:sock.bind(('127.0.0.1',0));return sock.getsockname()[1]

class Services(AbstractContextManager):
 def __enter__(self):
  self.temp=tempfile.TemporaryDirectory(prefix='splime-repro-');self.root=Path(self.temp.name).resolve();self.children=[];self.logs=[];self.clients={};self.machine_tokens={};return self
 def start(self,label,args):
  log=(self.root/(label+'.log')).open('wb');self.logs.append(log)
  env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',UV_LINK_MODE='copy',SPL_DAEMON_SECRET_BACKEND='file',XDG_CONFIG_HOME=str(self.root/'config'),XDG_DATA_HOME=str(self.root/'data'),XDG_CACHE_HOME=str(self.root/'cache'))
  proc=subprocess.Popen([sys.executable,*args],stdout=log,stderr=subprocess.STDOUT,env=env,start_new_session=True);self.children.append(proc);return proc
 def ready(self,predicate,proc):
  deadline=time.monotonic()+25
  while not predicate():
   assert proc.poll()is None,'service stopped during startup'
   assert time.monotonic()<deadline,'service startup timeout'
   time.sleep(.02)
 def local(self,label='author',register=True):
  home=self.root/label;p=port();proc=self.start(label,['-m','spl.daemon','serve','--host','127.0.0.1','--port',str(p),'--home',str(home)])
  def endpoint_ready():
   path=home/'daemon-endpoint.json'
   return path.exists() and ('127.0.0.1:'+str(p)) in path.read_text()
  self.ready(endpoint_ready,proc)
  client=SPLClient(daemon_home=home)
  if register:client.register_env('default',python=sys.executable)
  self.clients[label]=client;return client
 def central(self):
  home=self.root/'server'
  subprocess.run([sys.executable,'-m','daemon_server','init-db','--home',str(home)],check=True,capture_output=True)
  r=subprocess.run([sys.executable,'-m','daemon_server','bootstrap-admin','--home',str(home),'--user','qa-owner','--email','qa@example.invalid','--display-name','QA Owner','--session-minutes','60'],capture_output=True,text=True)
  assert r.returncode==0,r.stderr
  self.token=json.loads(r.stdout)['token']['token'];p=port();self.server='http://127.0.0.1:'+str(p)
  proc=self.start('server',['-m','daemon_server','serve','--development','--host','127.0.0.1','--port',str(p),'--home',str(home)])
  def health():
   try:return http(self.server+'/health')is not None
   except urllib.error.URLError:return False
  self.ready(health,proc);return self
 def connected(self,label):
  self.local(label)
  cred=http(self.server+'/daemon-enrollment',self.token,dict(machine_id=label,display_name=label,server_url=self.server),'POST')
  self.machine_tokens[label]=cred['machine_token']['token']
  client=SPLClient(daemon_home=self.root/label,server_url=self.server,machine_id=label,machine_token=cred['machine_token']['token'],user_token=self.token,heartbeat_interval_seconds=2)
  self.clients[label]=client;return client
 def __exit__(self,*exc):
  if exc and exc[0] is not None and os.environ.get('SPL_GOLDEN_EVIDENCE'):
   out=Path(os.environ['SPL_GOLDEN_EVIDENCE']);out.mkdir(parents=True,exist_ok=True)
   logs={}
   for label in ['server','worker','author']:
    path=self.root/(label+'.log')
    if path.is_file():
     value=path.read_text(errors='replace')[-131072:]
     for secret in [getattr(self,'token',''),*self.machine_tokens.values()]:
      if secret:value=value.replace(secret,'<redacted>')
     logs[label]=re.sub(r'[A-Za-z0-9_-]{24,}','<redacted>',value)
   with gzip.open(out/('cluster-failure-'+str(time.time_ns())+'.json.gz'),'wt') as stream:json.dump(logs,stream)
  for proc in reversed(self.children):
   if proc.poll()is None:os.killpg(proc.pid,signal.SIGTERM)
  for proc in self.children:
   try:proc.wait(timeout=5)
   except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait(timeout=5)
  for log in self.logs:log.close()
  self.temp.cleanup()
