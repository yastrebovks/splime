"""Small, client-only MCP Streamable HTTP session. No server requests, roots,
sampling, execution of local commands, redirects, reconnection or call retries.
"""
import http.client
import json
import re
import time
from urllib.parse import urlsplit
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from . import outbound
from .local_python.service import PythonFailure
from .validation import digest

VERSIONS=('2025-11-25','2025-06-18','2025-03-26')
MAX=1<<20


def reject(message='Unexpected MCP server response.',code='mcp_response'):
    raise PythonFailure(code,409,message)


def endpoint(value):
    if isinstance(value,str) and len(value)<=2048 and not re.search(r'[^\x21-\x7e]|[\\?#]',value):
        try:
            u=urlsplit(value)
            if (u.hostname and u.username is None and u.port!=0 and '%' not in u.hostname
                    and (u.scheme=='https' or u.scheme=='http' and u.hostname in ('localhost','127.0.0.1','::1'))):
                return u
        except ValueError:
            pass
    reject('Use HTTPS or local HTTP without credentials, query or fragment.','mcp_url')


def bounded_schema(schema,depth=0):
    """A deliberately finite data-only subset. No remote references or evaluation."""
    if depth>12 or not isinstance(schema,dict) or (depth==0 and 'properties' not in schema and schema.get('required')):
        return False
    allowed={'$schema','type','description','title','default','examples','enum','const',
             'required','properties','additionalProperties','items','minimum','maximum',
             'exclusiveMinimum','exclusiveMaximum','maxLength','minLength','minItems',
             'maxItems','format','readOnly','writeOnly','deprecated','minProperties','maxProperties'}
    if set(schema)-allowed or (depth==0 and schema.get('type')!='object'):
        return False
    props=schema.get('properties',{})
    if not isinstance(props,dict) or len(props)>128 or any(
            not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,99}',k)
            or k in ('__proto__','constructor','prototype') or not bounded_schema(v,depth+1)
            for k,v in props.items()):
        return False
    if 'items' in schema and not bounded_schema(schema['items'],depth+1):
        return False
    extra=schema.get('additionalProperties',True)
    return type(extra) is bool or bounded_schema(extra,depth+1)


def compatible(schema):
    if not bounded_schema(schema):
        return False
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return False
    return True


def parse(raw):
    def invalid(_):
        raise ValueError('non-finite number')
    def unique(pairs):
        obj=dict(pairs)
        if len(obj)!=len(pairs):
            raise ValueError('duplicate key')
        return obj
    data=json.loads(raw,object_pairs_hook=unique,parse_constant=invalid)
    json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
    return data


class Session:
    def __init__(self,service,record,seconds=15):
        self.store=service.store
        self.url=endpoint(record['url'])
        self.deadline=time.monotonic()+seconds
        self.headers={'Accept':'application/json, text/event-stream','Content-Type':'application/json'}
        if record.get('secret'):
            self.headers['Authorization']='Bearer '+service.mcp.secrets.get(record['secret'])
        self.counter=0
        self.remaining=MAX
        self.current=None

    def left(self):
        left=self.deadline-time.monotonic()
        if left<=0:
            raise TimeoutError
        return left

    def read(self,response,request_id):
        mime=response.getheader('Content-Type','').split(';',1)[0].strip().lower()
        if mime=='application/json':
            data=bytearray()
            while True:
                self.left()
                piece=response.read1(min(self.remaining+1,65536))
                if not piece:break
                self.remaining-=len(piece)
                if self.remaining<0:reject()
                data.extend(piece)
            return parse(data)
        if mime!='text/event-stream':reject()
        data=[]
        while True:
            self.left()
            line=response.readline(min(self.remaining+1,65537))
            self.remaining-=len(line)
            if not line or self.remaining<0 or len(line)>65536:reject()
            line=line.rstrip(b'\r\n')
            if line.startswith(b'data:'):data.append(line[5:].lstrip(b' '))
            if not line and data:
                obj=parse(b'\n'.join(data))
                data=[]
                if not isinstance(obj,dict) or 'method' in obj and 'id' in obj:reject()
                if obj.get('id')==request_id:return obj

    def rpc(self,method,params=None,notify=False):
        self.counter+=1
        obj={'jsonrpc':'2.0','method':method}
        if params is not None:obj['params']=params
        if not notify:obj['id']=self.counter
        body=json.dumps(obj,allow_nan=False).encode()
        if len(body)>MAX:reject()
        conn=outbound.connection(self.store,self.url,min(self.left(),10))
        self.current=conn
        try:
            conn.request('POST',self.url.path or '/',body,headers=self.headers)
            with conn.getresponse() as response:
                if response.status in (401,403):reject('The server refused access. Check the token.','mcp_auth')
                if notify and response.status==202:return None
                if notify or response.status!=200:reject()
                session=response.getheader('Mcp-Session-Id')
                if method=='initialize' and session is not None:
                    if not re.fullmatch('[!-~]{1,512}',session):reject()
                    self.headers['Mcp-Session-Id']=session
                reply=self.read(response,self.counter)
        finally:
            conn.close()
            self.current=None
        if (not isinstance(reply,dict) or reply.get('jsonrpc')!='2.0'
                or type(reply.get('id')) is not int or reply['id']!=self.counter
                or 'error' in reply or 'method' in reply or not isinstance(reply.get('result'),dict)):
            reject()
        return reply['result']

    def close(self):
        if 'Mcp-Session-Id' not in self.headers:return
        try:
            conn=outbound.connection(self.store,self.url,min(self.left(),2))
            try:
                conn.request('DELETE',self.url.path or '/',headers=self.headers)
                conn.getresponse().close()
            finally:
                conn.close()
        except (OSError,http.client.HTTPException):
            return

    def discover(self):
        hello=self.rpc('initialize',dict(protocolVersion=VERSIONS[0],capabilities={},
                        clientInfo={'name':'SPLime Personal','version':'0.7.6'}))
        capabilities=hello.get('capabilities')
        if (hello.get('protocolVersion') not in VERSIONS or not isinstance(capabilities,dict)
                or not isinstance(capabilities.get('tools'),dict)):reject()
        self.headers['MCP-Protocol-Version']=hello['protocolVersion']
        self.rpc('notifications/initialized',notify=True)
        cursor=None
        tools={}
        for _ in range(16):
            page=self.rpc('tools/list',{'cursor':cursor} if cursor else {})
            if not isinstance(page.get('tools'),list):reject()
            for tool in page['tools']:
                if not isinstance(tool,dict) or len(tools)>=128:reject()
                name=tool.get('name')
                if (not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9_.-]{1,128}',name)
                        or name in tools):reject()
                inp,out=tool.get('inputSchema'),tool.get('outputSchema')
                if isinstance(inp,dict) and 'properties' not in inp:
                    inp={**inp,'properties':{}}
                ok=(len(json.dumps(tool))<=32768 and compatible(inp) and (out is None or compatible(out)))
                description=tool.get('description','')
                tools[name]=dict(name=name,pin=digest(tool),supported=ok,inputs=inp if ok else {},
                                 output=out if ok else None,
                                 description=description[:500] if isinstance(description,str) else '')
            cursor=page.get('nextCursor')
            if cursor is None:return tools
            if not isinstance(cursor,str) or not 0<len(cursor)<=1024:reject()
        reject()

    def call(self,tool,args):
        self.remaining=MAX
        result=self.rpc('tools/call',dict(name=tool['name'],arguments=args))
        if type(result.get('isError',False)) is not bool:reject()
        if result.get('isError'):reject('The MCP tool reported an error.','mcp_tool_error')
        content=result.get('content')
        if not isinstance(content,list):reject()
        data=result.get('structuredContent')
        if tool['output'] is not None:
            if not Draft202012Validator(tool['output']).is_valid(data):reject()
        elif data is None:
            if any(not isinstance(v,dict) or v.get('type')!='text' or not isinstance(v.get('text'),str)
                   for v in content):reject()
            data='\n'.join(v['text'] for v in content)
        elif not isinstance(data,dict):reject()
        if len(json.dumps(data,ensure_ascii=False).encode())>262144:reject()
        return data
