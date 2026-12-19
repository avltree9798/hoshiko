"""Pinned Git revisions and CI deliveries over authenticated developer APIs."""
from __future__ import annotations
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path,PurePosixPath
import re
import shutil
import signal
import tarfile
import time
import uuid
from urllib.parse import urlsplit
from ._manifest import load_manifest,manifest_path
from ._configuration import manifest_toml
from ._releases import artifact_digest

MAX_SOURCE=64*1024*1024
MAX_REPOSITORY=256*1024*1024


def repository_config(fields):
    repository=fields.get('repository');branch=fields.get('branch','main');directory=fields.get('project_dir','.')
    if not isinstance(repository,str) or len(repository)>2048 or any(ord(c)<32 for c in repository):raise ValueError('invalid repository')
    url=urlsplit(repository)
    if Path(repository).is_absolute():
        if not Path(repository).is_dir():raise ValueError('local repository directory does not exist')
    elif url.scheme not in ('https','ssh') or not url.hostname or url.password or url.query or url.fragment or (url.scheme=='https' and url.username):raise ValueError('use HTTPS/SSH without embedded credentials, or a local repository directory')
    if not isinstance(branch,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}',branch) or '..' in branch or branch.endswith(('/','.')):raise ValueError('invalid branch')
    if not isinstance(directory,str) or len(directory)>256 or '\\' in directory or PurePosixPath(directory).is_absolute() or '..' in PurePosixPath(directory).parts:raise ValueError('project_dir must stay within the repository')
    for key in ('enable_previews','require_tests'):
        if key in fields and type(fields[key]) is not bool:raise ValueError(key+' must be boolean')
    return dict(repository=repository,branch=branch,project_dir=directory,enable_previews=fields.get('enable_previews',False),require_tests=fields.get('require_tests',False))


async def git(args,folder,limit=65536):
    env=dict(os.environ,GIT_TERMINAL_PROMPT='0',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull)
    command=['git','-c','core.hooksPath='+os.devnull,'-c','protocol.file.allow=always','--git-dir',str(folder/'repository'),*args]
    proc=await asyncio.create_subprocess_exec(*command,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,env=env,start_new_session=True)
    async def read(stream,maximum):
        output=bytearray()
        while chunk:=await stream.read(65536):
            output.extend(chunk)
            if len(output)>maximum:raise ValueError('Git output exceeds its size limit')
        return bytes(output)
    async def watch():
        while proc.returncode is None:
            def directory_size():
                total=0
                for path in folder.rglob('*'):
                    try:
                        if path.is_file():total+=path.stat().st_size
                    except FileNotFoundError:pass
                return total
            size=await asyncio.to_thread(directory_size)
            if size>MAX_REPOSITORY:raise ValueError('repository exceeds 256 MiB')
            await asyncio.sleep(.2)
    tasks=[asyncio.create_task(read(proc.stdout,limit)),asyncio.create_task(read(proc.stderr,65536)),asyncio.create_task(proc.wait()),asyncio.create_task(watch())]
    try:
        output,error,_,_=await asyncio.wait_for(asyncio.gather(*tasks),60)
        if proc.returncode:raise ValueError('Git failed: '+error.decode(errors='replace')[-2000:])
        return output
    finally:
        if proc.returncode is None:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            await proc.wait()
        for task in tasks:
            if not task.done():task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


def extract_source(archive,destination):
    destination.mkdir(mode=0o700);total=0;count=0
    with tarfile.open(fileobj=io.BytesIO(archive),mode='r:') as stream:
        for item in stream:
            path=PurePosixPath(item.name)
            if path.is_absolute() or '..' in path.parts or '\\' in item.name or len(item.name)>1024 or any(ord(c)<32 for c in item.name):raise ValueError('unsafe Git archive path')
            if not (item.isdir() or item.isfile()):raise ValueError('Git source cannot contain symlinks, hardlinks or special files')
            if any(part in ('.env','.dev.vars') or part.startswith('.env.') for part in path.parts):continue
            target=destination.joinpath(*path.parts)
            if item.isdir():target.mkdir(mode=0o700,parents=True,exist_ok=True);continue
            total+=item.size;count+=1
            if total>MAX_SOURCE or count>10000:raise ValueError('source exceeds 64 MiB or 10,000 files')
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with stream.extractfile(item) as source,target.open('xb') as output:shutil.copyfileobj(source,output)
            target.chmod(0o600)


class Delivery:
    def __init__(self,sup):
        self.sup=sup;self.conn=sup.control.conn
        self.conn.executescript('''CREATE TABLE IF NOT EXISTS git_connections(app TEXT PRIMARY KEY,data TEXT);
        CREATE TABLE IF NOT EXISTS ci_runs(id TEXT PRIMARY KEY,app TEXT,delivery TEXT,intent TEXT,created REAL,data TEXT,UNIQUE(app,delivery));
        CREATE INDEX IF NOT EXISTS ci_runs_app ON ci_runs(app,created);''')
        for rid,raw in self.conn.execute('SELECT id,data FROM ci_runs').fetchall():
            value=json.loads(raw)
            if value['status'] in ('queued','running'):value.update(status='failed',error='Delivery interrupted by supervisor restart; inspect active state and submit a new delivery.');self.save(value)

    def configuration(self,app):
        row=self.conn.execute('SELECT data FROM git_connections WHERE app=?',(app,)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self,app,rid):
        row=self.conn.execute('SELECT data FROM ci_runs WHERE app=? AND id=?',(app,rid)).fetchone()
        if row is None:raise ValueError('unknown CI run for this application')
        return json.loads(row[0])

    def save(self,value):self.conn.execute('UPDATE ci_runs SET data=? WHERE id=?',(json.dumps(value),value['id']))

    async def call(self,request,dep):
        action=request.get('action','get');app=dep.manifest.name;principal=request.get('_principal')
        if action=='configure':
            self.sup.access.require(principal,'*','admin');self.sup.access.require(principal,app,'deploy')
            value=repository_config(request);value.update(updated_at=time.time(),updated_by=principal or 'operator')
            self.conn.execute('INSERT OR REPLACE INTO git_connections VALUES(?,?)',(app,json.dumps(value)));return value
        if action=='disconnect':
            self.sup.access.require(principal,'*','admin');self.conn.execute('DELETE FROM git_connections WHERE app=?',(app,));return {'disconnected':True}
        if action=='get' and request.get('id'):return self.get(app,request['id'])
        config=self.configuration(app)
        if action in ('get','list'):
            rows=self.conn.execute('SELECT data FROM ci_runs WHERE app=? ORDER BY created DESC LIMIT 100',(app,)).fetchall()
            return {'connection':config,'items':[json.loads(row[0]) for row in rows]}
        if not config:raise ValueError('connect a repository first')
        if action=='workflow':return {'filename':'hoshiko.yml','content_type':'text/yaml','content':workflow(app,config['branch'])}
        if action!='deliver':raise ValueError('unknown Git/CI action')
        self.sup.access.require(principal,app,'deploy')
        commit=request.get('commit');pr=request.get('pull_request');branch=request.get('branch',config['branch']);key=request.get('delivery_id') or uuid.uuid4().hex
        if not isinstance(commit,str) or not re.fullmatch(r'(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})',commit):raise ValueError('commit must be a full Git object ID')
        commit=commit.lower()
        if pr is not None:
            if type(pr) is not int or not 1<=pr<=1000000:raise ValueError('invalid pull request number')
            if not config['enable_previews']:raise ValueError('PR preview deliveries are disabled')
            self.sup.access.require(principal,app,'preview')
        elif branch!=config['branch']:raise ValueError('delivery branch does not match the connected branch')
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',key):raise ValueError('invalid delivery_id')
        intent=json.dumps({'commit':commit,'pull_request':pr,'branch':branch},sort_keys=True)
        old=self.conn.execute('SELECT id,intent FROM ci_runs WHERE app=? AND delivery=?',(app,key)).fetchone()
        if old:
            if old[1]!=intent:raise ValueError('delivery_id reused for another revision')
            value=self.get(app,old[0]);return {'run':old[0],'job':value.get('job'),'completed':value['status'] in ('succeeded','failed'),'status':value['status'],'error':value.get('error'),'result':value.get('result')}
        if type(request.get('expected_version')) is not int or request['expected_version']!=dep.version:raise ValueError('active version changed; refresh before delivery')
        rid=uuid.uuid4().hex;value={'id':rid,'app':app,'commit':commit,'branch':branch,'pull_request':pr,'status':'queued','created_at':time.time(),'created_by':principal or 'operator','error':None}
        self.conn.execute('INSERT INTO ci_runs VALUES(?,?,?,?,?,?)',(rid,app,key,intent,value['created_at'],json.dumps(value)))
        async def run(progress):
            value['status']='running';self.save(value)
            try:
                result=await self.deliver(dep,request,config,commit,pr,rid,progress)
                value.update(status='succeeded',result=result);self.save(value);return result
            except BaseException as exc:value.update(status='failed',error=str(exc)[:2000]);self.save(value);raise
        job=self.sup.jobs.start('git-delivery',run);job.app=app;value['job']=job.id;self.save(value);return {'run':rid,'job':job.id}

    async def deliver(self,dep,request,config,commit,pr,rid,progress):
        principal=request.get('_principal');app=dep.manifest.name
        work=self.sup.data.root/'uploads'/('git-'+uuid.uuid4().hex);work.mkdir(mode=0o700,parents=True)
        try:
            progress('Fetching the connected repository at its configured ref')
            await git(['init','--bare'],work)
            ref='refs/pull/'+str(pr)+'/head' if pr is not None else 'refs/heads/'+config['branch']
            await git(['fetch','--quiet','--depth=1','--no-tags','--',config['repository'],ref],work)
            resolved=(await git(['rev-parse','FETCH_HEAD^{commit}'],work)).decode().strip().lower()
            if resolved!=commit:raise ValueError('requested commit is not the current connected branch/PR head')
            archive=await git(['archive','--format=tar',commit],work,MAX_SOURCE)
            await asyncio.to_thread(extract_source,archive,work/'source')
            project=(work/'source'/config['project_dir']).resolve()
            if not project.is_relative_to((work/'source').resolve()):raise ValueError('project directory escaped the repository')
            manifest=load_manifest(project)
            if manifest.name!=app:raise ValueError('repository manifest must keep the connected application name')
            checks={'status':'not_configured'}
            if (project/'hoshiko.test.json').exists():
                self.sup.access.require(principal,app,'invoke');progress('Running fixture checks in an isolated runtime')
                from ._testkit import run_project
                checks=await asyncio.to_thread(run_project,project)
                if checks['failed']:raise ValueError('fixture checks failed; no release or preview was activated')
            elif config['require_tests']:raise ValueError('this connection requires hoshiko.test.json')
            self.sup.access.require(principal,app,'deploy')
            if self.configuration(app)!=config:raise ValueError('repository connection changed during delivery')
            if self.sup._require_active(app).version!=request['expected_version']:raise ValueError('active version changed during delivery')
            if pr is not None:
                self.sup.access.require(principal,app,'preview');slug='pr-'+str(pr)
                preview=self.sup.catalog.preview(manifest,dep.app_id,slug);generation=uuid.uuid4().hex
                existing=self.conn.execute('SELECT app FROM preview_environments WHERE parent=? AND name=?',(app,slug)).fetchone()
                if not existing and preview.name in {name for _,name in self.sup.control.applications()}:raise ValueError('preview application name already in use')
                self.conn.execute('INSERT INTO preview_environments VALUES(?,?,?,?,0,?) ON CONFLICT(parent,name) DO UPDATE SET deleted=0,generation=excluded.generation',(app,slug,preview.name,time.time(),generation))
                manifest_path(project).write_text(manifest_toml(preview))
                result=await self.sup.deploy(project,{'_parent_version':(app,dep.version),'_preview_generation':(app,slug,generation),'_principal':principal},progress)
                return {'commit':commit,'preview':preview.name,'version':result['version'],'checks':checks}
            result=await self.sup.deploy(project,{'_build_only':True,'_expected_version':dep.version,'_principal':principal},progress)
            release=self.sup.releases.create(app,dep.version,{'name':'git-'+commit[:12]+'-'+rid[:8],'commit':commit,'notes':'Built by Git/CI delivery '+rid},principal or 'operator')
            candidate=self.sup._load_deployment(dict(app_id=dep.app_id,version=result['version'],kind='build'))
            self.sup.releases.transition(release['id'],'ready',principal or 'operator',version=result['version'],artifact_digest=await asyncio.to_thread(artifact_digest,candidate.source_dir))
            return {'commit':commit,'release':release['id'],'version':result['version'],'checks':checks}
        finally:await asyncio.to_thread(shutil.rmtree,work,True)


def workflow(app,branch):
    # No checkout or third-party action is necessary; the server fetches and pins source itself.
    script='''import json,os,time,urllib.request
from urllib.parse import urlsplit
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
opener=urllib.request.build_opener(NoRedirect())
base=os.environ['HOSHIKO_REMOTE'].rstrip('/')
token=os.environ['HOSHIKO_TOKEN']
if not token:raise SystemExit('No deployment token; fork PRs are not automatically trusted')
parts=urlsplit(base)
if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:raise SystemExit('Use a reachable HTTPS admin URL without credentials or query')
app=os.environ['HOSHIKO_APP']
def call(path,payload=None):
    req=urllib.request.Request(base+path,data=json.dumps(payload).encode() if payload else None,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    with opener.open(req,timeout=60) as response:return json.load(response)
status=call('/api/status')
version=next(item['version'] for item in status['apps'] if item['name']==app)
payload={'app':app,'feature':'git','action':'deliver','commit':os.environ['HOSHIKO_COMMIT'],'branch':os.environ['HOSHIKO_BRANCH'],'expected_version':version,'delivery_id':os.environ['HOSHIKO_DELIVERY']}
if os.environ.get('HOSHIKO_PR'):payload['pull_request']=int(os.environ['HOSHIKO_PR'])
result=call('/api/platform/developer',payload)
if result.get('completed'):
    if result.get('status')!='succeeded':raise SystemExit(result.get('error') or 'Previous delivery failed')
    print(json.dumps(result));raise SystemExit(0)
for attempt in range(600):
    job=call('/api/jobs/'+result['job'])
    if job['done']:
        if not job['ok']:raise SystemExit(job.get('error') or 'Delivery failed')
        print(json.dumps(job['result']));break
    time.sleep(2)
else:raise SystemExit('Delivery still running; inspect the CI run in Hoshiko')
'''
    return 'name: Hoshiko delivery\non:\n  push:\n    branches: ['+json.dumps(branch)+']\n  pull_request:\n    branches: ['+json.dumps(branch)+']\n  workflow_dispatch:\npermissions:\n  contents: read\njobs:\n  deliver:\n    runs-on: ubuntu-latest\n    env:\n      HOSHIKO_REMOTE: ${{ secrets.HOSHIKO_REMOTE }}\n      HOSHIKO_TOKEN: ${{ secrets.HOSHIKO_TOKEN }}\n      HOSHIKO_APP: '+json.dumps(app)+'\n      HOSHIKO_COMMIT: ${{ github.event.pull_request.head.sha || github.sha }}\n      HOSHIKO_BRANCH: ${{ github.ref_name }}\n      HOSHIKO_PR: ${{ github.event.pull_request.number }}\n      HOSHIKO_DELIVERY: ${{ github.run_id }}-${{ github.run_attempt }}\n    steps:\n      - name: Build pinned release or PR preview\n        shell: bash\n        run: |\n          python3 - <<\'PY\'\n'+''.join('          '+line+'\n' for line in script.splitlines())+'          PY\n'
