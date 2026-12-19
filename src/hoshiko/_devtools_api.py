"""Developer features share the existing principal, capability and job model."""
import asyncio
from ._tooling import artifact
from ._mcp import TOOLS,PROTOCOL


class DeveloperAPI:
    def __init__(self,sup):self.sup=sup

    async def call(self,request):
        app=request.get('app');principal=request.get('_principal');feature=request.get('feature');action=request.get('action','get')
        if feature=='snapshots':return await self.sup.snapshots.call(request)
        self.sup.access.require(principal,app,'read')
        dep=self.sup._require_active(app)
        if dep.manifest.name=='hoshiko-console':raise ValueError('developer tools apply to user applications')
        if feature=='metrics':return await self.sup.metrics.snapshot(dep.app_id,request.get('window','24h'),request.get('version'))
        if feature=='logs':
            from ._observability import redact
            limit=request.get('limit',100);after=request.get('after',0)
            if type(limit) is not int or not 1<=limit<=200 or type(after) is not int or after<0:raise ValueError('invalid log limit or cursor')
            result=self.sup.log_ring.since(after,app,limit=limit,strict_app=True)
            secrets=list(self.sup.control.secrets(dep.app_id).values())
            def clean(value,depth=0):
                if depth>8:return '[Nested data omitted]'
                if isinstance(value,str):return redact(value,secrets)
                if isinstance(value,list):return [clean(item,depth+1) for item in value[:200]]
                if isinstance(value,dict):return {redact(key,secrets):clean(item,depth+1) for key,item in list(value.items())[:100]}
                return value
            return clean(result)
        if feature=='environments':return await self.sup.environments.call(request,dep)
        if feature=='git':return await self.sup.delivery.call(request,dep)
        if feature=='traces':
            if action=='list' or action=='get' and not request.get('id'):return self.sup.observability.list_traces(app,request.get('limit',50),request.get('cursor'))
            if action=='get':
                self.sup.observability.trace(request.get('id'),[app])
                allowed=[name for name in self.sup.user_apps() if self.sup.access.allowed(principal,name,'read')]
                return self.sup.observability.trace(request['id'],allowed)
            raise ValueError('unknown trace action')
        if feature=='errors':
            if action=='list' or action=='get' and not request.get('id'):return self.sup.observability.list_errors(app,request.get('limit',50),request.get('state','open'))
            if action=='get':return self.sup.observability.error(app,request.get('id'))
            if action in ('resolve','reopen'):
                self.sup.access.require(principal,app,'deploy')
                return self.sup.observability.resolve(app,request.get('id'),action=='resolve',principal or 'operator')
            raise ValueError('unknown error action')
        if feature=='testing':
            from ._testkit import validate_spec,run_project
            if action=='template':return {'seeds':[],'requests':[{'path':'/health','status':200}]}
            if action!='run':raise ValueError('unknown testing action')
            self.sup.access.require(principal,app,'deploy');self.sup.access.require(principal,app,'invoke')
            if request.get('expected_version')!=dep.version:raise ValueError('active version changed; refresh before testing')
            spec=validate_spec(request.get('spec'))
            async def run(progress):
                self.sup.access.require(principal,app,'deploy');self.sup.access.require(principal,app,'invoke')
                progress('Starting a disposable runtime with isolated resources')
                result=await asyncio.to_thread(run_project,dep.source_dir,spec)
                progress(str(result['passed'])+' passed; '+str(result['failed'])+' failed')
                return result
            job=self.sup.jobs.start('test-run',run);job.app=app
            return {'job':job.id}
        if feature=='tooling':
            if action=='generate':return artifact(request.get('kind'),dep.manifest,request.get('language','python'))
            if action=='get':return {'artifacts':['openapi','client','bindings','completion'],'client_languages':['python','typescript'],'completion_shells':['bash','zsh']}
            raise ValueError('unknown tooling action')
        if feature=='mcp' and action=='get':
            return {'protocol':PROTOCOL,'transport':'stdio','read_only_default':True,'tools':[{'name':name,'description':tool[0],'write':tool[1],'inputSchema':tool[2]} for name,tool in TOOLS.items()]}
        raise ValueError('unknown developer feature or action')
