"""MCP 2025-11-25 stdio binding over the existing authenticated management API.

No parallel authority plane: the target server enforces its normal capabilities.
Writes require an explicit startup flag; secret values and arbitrary SQL are not tools.
"""
from __future__ import annotations

import json
import sys
from importlib import resources

PROTOCOL='2025-11-25'
MAX_MESSAGE=2*1024*1024


def field(kind='string',**options):return dict(type=kind,**options)


def schema(properties,required=()):
    return dict(type='object',properties=properties,required=list(required),additionalProperties=False)


APP=field(minLength=1,maxLength=63)
ID=field(minLength=1,maxLength=128)
PAGE={'limit':field('integer',minimum=1,maximum=100),'cursor':field(maxLength=4096)}

# Each entry is a closed contract. Never merge a model-provided management op or identity.
TOOLS={
    'list_apps':('List applications visible to this credential.',False,schema({}),'status',{}),
    'read_docs':('Read a built-in Hoshiko guide, or list guides when page is omitted.',False,schema({'page':field(maxLength=80)}),None,{}),
    'search_docs':('Search installed platform documentation.',False,schema({'query':field(minLength=1,maxLength=200)},['query']),None,{}),
    'get_configuration':('Read deployed configuration. Contains plaintext variables, never stored secret values.',False,schema({'app':APP},['app']),'configuration_get',{}),
    'list_resources':('List permitted independent resources and their application bindings.',False,schema({'app':APP,'kind':field(enum=['database','bucket','store','queue']),**PAGE}),'catalog_manage',{'action':'list'}),
    'get_resource_schema':('Read user table/view schema for an authorized database resource.',False,schema({'id':ID},['id']),'resource_explore',{'action':'schema'}),
    'list_releases':('List named application releases.',False,schema({'app':APP,**PAGE},['app']),'release_manage',{'action':'list'}),
    'get_release':('Read release changes, readiness results and rollback compatibility.',False,schema({'app':APP,'id':ID},['app','id']),'release_manage',{'action':'get'}),
    'get_job':('Poll a known operation job; use count as the next after offset.',False,schema({'id':ID,'after':field('integer',minimum=0)},['id']),'job_poll',{}),
    'create_release':('Create a release draft. This does not build or activate code.',True,schema({'app':APP,'name':field(minLength=1,maxLength=80),'notes':field(maxLength=4000),'commit':field(maxLength=64),'request_key':ID,'checks':field('array',minItems=1,maxItems=5,items=schema({'path':field(),'status':field('integer',minimum=200,maximum=499)},['path']))},['app','name']),'release_manage',{'action':'create'}),
}
for _action in ('build','verify','promote','rollback'):
    props={'app':APP,'id':ID};required=['app','id']
    if _action in ('promote','rollback'):props['expected_version']=field('integer',minimum=1);required.append('expected_version')
    TOOLS[_action+'_release']=(dict(build='Freeze saved workspace files without changing traffic.',verify='Run checks with real application bindings; endpoints can have side effects.',promote='Activate a verified artifact and run post-promotion checks.',rollback='Restore previous code when compatible; data is retained.')[_action],True,schema(props,required),'release_manage',{'action':_action})


def developer_tool(name,feature,action,description,write=False,properties=None,required=('app',)):
    TOOLS[name]=(description,write,schema({'app':APP,**(properties or {})},required),'developer_manage',{'feature':feature,'action':action})

for name,feature in (('list_traces','traces'),('list_errors','errors'),('list_ci_runs','git'),('list_environments','environments')):
    developer_tool(name,feature,'list','List authorized '+feature+' records.',properties=PAGE if feature=='traces' else {})
for name,feature in (('get_trace','traces'),('get_error','errors'),('get_ci_run','git'),('get_promotion_plan','environments')):
    developer_tool(name,feature,'get','Inspect an authorized '+feature+' record.',properties={'id':ID},required=('app','id'))
developer_tool('get_metrics','metrics','get','Read measured HTTP metrics for this application.',properties={'window':field(enum=['1h','6h','24h']),'version':field('integer',minimum=1)})
developer_tool('get_logs','logs','get','Read bounded, credential-redacted application log entries.',properties={'after':field('integer',minimum=0),'limit':field('integer',minimum=1,maximum=200)})
for name,action,write in (('list_snapshots','list',False),('create_snapshot','create',True)):
    developer_tool(name,'snapshots',action,'Inspect or capture a database/bucket restore point; resource grants apply.',write,{'id':ID},('id',))
developer_tool('get_snapshot','snapshots','get','Inspect snapshot metadata; no resource data is returned.',properties={'snapshot_id':ID},required=('snapshot_id',))
developer_tool('restore_snapshot_copy','snapshots','restore_copy','Restore an unbound resource copy. Never replaces live data; administration required.',True,{'snapshot_id':ID,'name':field(minLength=1,maxLength=128)},('snapshot_id','name'))
developer_tool('resolve_error','errors','resolve','Mark an error group resolved; new occurrences reopen it.',True,{'id':ID},('app','id'))
developer_tool('deliver_git_revision','git','deliver','Build a pinned connected Git branch revision or trusted PR preview.',True,{'commit':field(minLength=40,maxLength=64),'branch':field(),'pull_request':field('integer',minimum=1,maximum=1000000),'delivery_id':ID,'expected_version':field('integer',minimum=1)},('app','commit','expected_version'))
developer_tool('plan_environment_promotion','environments','plan','Review a verified release with target-specific bindings and configuration.',True,{'name':field(),'source_release':ID,'expected_version':field('integer',minimum=1)},('app','name','source_release','expected_version'))
for name,action in (('stage_environment_promotion','build'),('verify_environment_promotion','verify'),('promote_environment','promote')):
    properties={'id':ID};required=['app','id']
    if action=='promote':properties['expected_version']=field('integer',minimum=1);required.append('expected_version')
    developer_tool(name,'environments',action,'Operate on a reviewed target promotion plan. Target permissions and version guards apply.',True,properties,required)
developer_tool('run_isolated_tests','testing','run','Execute fixture tests in a disposable runtime. spec_json is a hoshiko.test.json document.',True,{'spec_json':field(maxLength=1024*1024),'expected_version':field('integer',minimum=1)},('app','spec_json','expected_version'))


class InvalidParams(ValueError):pass


def validate(value,spec,path='arguments'):
    kind=spec['type'];valid={'object':isinstance(value,dict),'string':isinstance(value,str),'integer':type(value) is int,'array':isinstance(value,list),'boolean':type(value) is bool}[kind]
    if not valid:raise InvalidParams(path+' must be '+kind)
    if kind=='object':
        if set(value)-set(spec['properties']):raise InvalidParams(path+' contains unknown fields')
        if set(spec.get('required',()))-set(value):raise InvalidParams(path+' is missing required fields')
        for key,item in value.items():validate(item,spec['properties'][key],path+'.'+key)
    if kind=='array':
        if not spec.get('minItems',0)<=len(value)<=spec.get('maxItems',100):raise InvalidParams(path+' has an invalid length')
        for item in value:validate(item,spec['items'],path+'[]')
    if kind=='string' and not spec.get('minLength',0)<=len(value)<=spec.get('maxLength',65536):raise InvalidParams(path+' has an invalid length')
    if kind=='integer' and not spec.get('minimum',-2**53)<=value<=spec.get('maximum',2**53):raise InvalidParams(path+' is outside its allowed range')
    if 'enum' in spec and value not in spec['enum']:raise InvalidParams(path+' has an unsupported value')


def docs():
    text=resources.files('hoshiko').joinpath('dashboard','docs','pages.js').read_text()
    return json.loads(text.removeprefix('window.DOC_PAGES = ').removesuffix(';\n'))


class MCPServer:
    def __init__(self,request,allow_writes=False):
        self.request=request;self.allow_writes=allow_writes;self.initialized=False;self.negotiated=False

    def available(self):return {name:tool for name,tool in TOOLS.items() if self.allow_writes or not tool[1]}

    def handle(self,message):
        rid=message.get('id') if isinstance(message,dict) else None
        def error(code,text):return {'jsonrpc':'2.0','id':rid,'error':{'code':code,'message':text}}
        if not isinstance(message,dict) or message.get('jsonrpc')!='2.0' or not isinstance(message.get('method'),str) or (rid is not None and type(rid) not in (int,str)):return error(-32600,'Invalid request')
        method=message['method'];params=message.get('params',{})
        if method.startswith('notifications/'):
            if method=='notifications/initialized' and self.negotiated:self.initialized=True
            return None
        if 'id' not in message:return None
        if not isinstance(params,dict):return error(-32602,'params must be an object')
        if method=='initialize':
            self.negotiated=True
            return {'jsonrpc':'2.0','id':rid,'result':{'protocolVersion':PROTOCOL,'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'hoshiko','version':'0.1.0'},'instructions':'Use read tools first. Writes must be enabled explicitly and remain subject to server permissions. Release verification calls real bindings.'}}
        # Modern clients can discover the supported legacy revision and use its handshake.
        if method=='server/discover':return error(-32601,'Use initialize with protocol version '+PROTOCOL)
        if method=='ping':return {'jsonrpc':'2.0','id':rid,'result':{}}
        if not self.initialized:return error(-32002,'Initialize the MCP session first')
        if method=='tools/list':
            if params.get('cursor'):return error(-32602,'unknown tools cursor')
            result={'tools':[dict(name=name,description=tool[0],inputSchema=tool[2],annotations={'readOnlyHint':not tool[1],'destructiveHint':tool[1],'openWorldHint':False}) for name,tool in self.available().items()]}
        elif method=='tools/call':
            try:
                if set(params)-{'name','arguments','_meta'}:raise InvalidParams('unknown tool call fields')
                name=params.get('name')
                if not isinstance(name,str) or name not in self.available():raise InvalidParams('unknown or disabled tool')
                _,write,contract,op,fixed=self.available()[name];args=params.get('arguments',{})
                validate(args,contract)
            except InvalidParams as exc:return error(-32602,str(exc))
            try:
                if name=='run_isolated_tests':args=dict(args);args['spec']=json.loads(args.pop('spec_json'))
                if op:result=self.request(dict(args,op=op,**fixed))
                else:
                    pages=docs()
                    if name=='search_docs':
                        query=args['query'].lower();result={'items':[{'id':p['id'],'title':p['title'],'description':p['description']} for p in pages if query in json.dumps(p).lower()][:20]}
                    elif args.get('page'):
                        result=next((p for p in pages if p['id']==args['page']),None)
                        if result is None:raise ValueError('unknown documentation page')
                    else:result={'items':[{'id':p['id'],'title':p['title']} for p in pages]}
                result={'content':[{'type':'text','text':json.dumps(result,ensure_ascii=False)}],'structuredContent':result,'isError':False}
                if write:print('MCP operation: '+name,file=sys.stderr)
            except (ValueError,RuntimeError,OSError) as exc:
                result={'content':[{'type':'text','text':str(exc)[:2000]}],'isError':True}
        else:return error(-32601,'Method not found')
        return {'jsonrpc':'2.0','id':rid,'result':result}


def serve(request,allow_writes=False,stdin=None,stdout=None):
    stdin=stdin or sys.stdin;stdout=stdout or sys.stdout;server=MCPServer(request,allow_writes)
    while True:
        line=stdin.readline(MAX_MESSAGE+1)
        if not line:break
        if len(line)>MAX_MESSAGE:
            while line and not line.endswith('\n'):line=stdin.readline(MAX_MESSAGE+1)
            reply={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Message exceeds 2 MiB'}}
        else:
            try:reply=server.handle(json.loads(line))
            except (ValueError,RecursionError):reply={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Parse error'}}
        if reply is not None:stdout.write(json.dumps(reply,ensure_ascii=False)+'\n');stdout.flush()
    return 0
