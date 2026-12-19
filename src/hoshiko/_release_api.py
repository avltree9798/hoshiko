"""Build-only artifacts, readiness checks, guarded promotion and schema-aware rollback."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid

from ._manifest import LEGACY_MANIFEST_NAME, MANIFEST_NAME, load_manifest
from ._platform import page_args
from ._releases import BUSY,artifact_digest


def changed_files(before_root, after_root, *, limit: int = 50, budget: int = 256 * 1024) -> list[dict]:
    """Changed source paths and diffs, without source values of manifests or secret files."""
    import difflib

    def entries(root):
        return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob('*') if p.is_file() and not p.is_symlink()
                and '__pycache__' not in p.parts and p.name not in ('.env', '.dev.vars', MANIFEST_NAME, LEGACY_MANIFEST_NAME)}

    before, after = entries(before_root), entries(after_root)
    changes = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path):
            continue
        change = dict(path=path, change='added' if path not in before else 'deleted' if path not in after else 'modified')
        old, new = before_root / path, after_root / path
        if len(changes) < limit and budget > 0 and all(not p.exists() or p.stat().st_size <= 65536 for p in (old, new)):
            try:
                a = old.read_text().splitlines(keepends=True) if old.exists() else []
                b = new.read_text().splitlines(keepends=True) if new.exists() else []
                diff = ''.join(difflib.unified_diff(a, b, fromfile='active/' + path, tofile='release/' + path))
                change['diff'] = diff[:budget]
                budget -= len(change['diff'])
            except UnicodeDecodeError:
                change['binary'] = True
        changes.append(change)
        if len(changes) >= 500:
            break
    return changes


class ReleaseAPI:
    def __init__(self,sup): self.sup=sup;self.store=sup.releases

    def permissions(self,principal,app,action):
        self.sup.access.require(principal,app,'read' if action in ('list','get') else 'deploy')
        if action in ('verify','promote','rollback'):self.sup.access.require(principal,app,'invoke')

    def active(self,app):
        dep=self.sup._require_active(app)
        if dep.manifest.name=='hoshiko-console':raise ValueError('platform updates are managed separately from application releases')
        return dep

    def secret_revision(self,dep):
        rows=self.sup.control.conn.execute('SELECT name,updated_at FROM secrets WHERE app_id=? ORDER BY name',(dep.app_id,)).fetchall()
        return hashlib.sha256(json.dumps([list(r) for r in rows]).encode()).hexdigest()

    def public(self,release,current):
        result={k:v for k,v in release.items() if k not in ('verified_secrets','schema_before')}
        result['is_active']=release['version']==current.version
        result['can_rollback']=bool(result['is_active'] and release.get('previous_version') and not release.get('rollback_blockers'))
        return result

    async def call(self,request):
        app=request.get('app');action=request.get('action','list');principal=request.get('_principal')
        if action not in ('list','get','create','build','verify','promote','rollback'):raise ValueError('unknown release action')
        self.permissions(principal,app,action);dep=self.active(app)
        if self.sup.dev:raise ValueError('release management requires hoshiko serve')
        if action=='list':
            limit,cursor=page_args(request);page=self.store.page(app,limit,cursor)
            page['items']=[self.public(r,dep) for r in page['items']]
            return page
        if action=='create':return self.public(self.store.create(app,dep.version,request,principal or 'operator'),dep)
        release=self.store.get(app,request.get('id'))
        if action=='get':
            result=self.public(release,dep);result['changes']=await self.changes(release,dep)
            if release['version']==dep.version and release.get('previous_version') and release['status'] not in BUSY:
                try:result['rollback_blockers']=await self.rollback_blockers(release,dep)
                except ValueError as exc:result['rollback_blockers']=[str(exc)]
                result['can_rollback']=not result['rollback_blockers']
            return result
        if release['status'] in BUSY:raise ValueError('a release operation is already running')
        if action=='build' and (release['version'] is not None or release['status'] not in ('draft','failed')):raise ValueError('this release already has a frozen artifact; create another release to capture new edits')
        if action=='verify' and (not release['version'] or release['status'] not in ('ready','verified','failed','healthy','unhealthy')):raise ValueError('build the release before verifying it')
        if action in ('promote','rollback'):
            if type(request.get('expected_version')) is not int or request['expected_version']!=dep.version:raise ValueError('active version changed; refresh and review before continuing')
            if action=='promote' and release['status']!='verified':raise ValueError('verify the release before promotion')
            if action=='rollback' and (not release.get('previous_version') or dep.version!=release['version'] or release['status'] not in ('healthy','unhealthy','failed')):raise ValueError('only the active promoted release can be rolled back')
        newstate={'build':'building','verify':'checking','promote':'promoting','rollback':'rolling_back'}[action]
        self.store.transition(release['id'],newstate,principal or 'operator',error=None)
        async def execute(progress):
            try:
                self.permissions(principal,app,action)
                return await getattr(self,action)(release,request,progress)
            except BaseException as exc:
                if self.store.get(app,release['id'])['status'] in BUSY:
                    self.store.transition(release['id'],'failed',principal or 'operator',error=str(exc)[:2000])
                raise
        job=self.sup.jobs.start('release-'+action,execute);job.app=app
        self.store.bind_job(release['id'],job.id)
        return {'job':job.id,'release':release['id']}

    async def changes(self,release,dep):
        if not release['version']:return {'files':[],'configuration':[],'migrations':[]}
        candidate=self.candidate(release,dep)
        if release.get('previous_version'):
            dep=self.sup._load_deployment(dict(app_id=dep.app_id,version=release['previous_version'],kind='build'))
        files=await asyncio.to_thread(changed_files, dep.source_dir, candidate.source_dir)
        before=dep.manifest.to_dict();after=candidate.manifest.to_dict()
        migrations=[dict(binding=binding,name=m.name) for binding,items in candidate.migrations.items() for m in items if not any(old.checksum==m.checksum and old.number==m.number for old in dep.migrations.get(binding,[]))]
        return dict(files=files,configuration=[key for key in sorted(set(before)|set(after)) if before.get(key)!=after.get(key)],migrations=migrations)

    def candidate(self,release,current):
        version=release.get('version')
        if type(version) is not int:raise ValueError('release has no built artifact')
        info=self.sup.control.conn.execute('SELECT kind,status FROM deployments WHERE app_id=? AND version=?',(current.app_id,version)).fetchone()
        if not info or info[0]!='build' or info[1]=='failed':raise ValueError('release artifact is unavailable')
        return self.sup._load_deployment(dict(app_id=current.app_id,version=version,kind='build'))

    async def build(self,release,request,progress):
        app=release['app'];dep=self.active(app)
        if dep.version!=release['base_version']:raise ValueError('active deployment changed since this draft; create a fresh release')
        workspace=await asyncio.to_thread(self.sup._workspace,app)
        if workspace.base_version!=dep.version:raise ValueError('workspace is based on an older version; rebase or reset it before building')
        if load_manifest(workspace.src).name!=app:raise ValueError('the release workspace must retain its application name')
        # deploy() immediately freezes source into its own immutable version directory.
        result=await self.sup.deploy(workspace.src,{'_build_only':True,'_expected_version':dep.version,'_principal':request.get('_principal')},progress)
        candidate=self.sup._load_deployment(dict(app_id=dep.app_id,version=result['version'],kind='build'))
        digest=await asyncio.to_thread(artifact_digest,candidate.source_dir)
        self.store.transition(release['id'],'ready',request.get('_principal') or 'operator',version=result['version'],artifact_digest=digest,check_results=[])
        return dict(release=release['id'],version=result['version'])

    async def preflight(self,release,candidate,principal):
        digest=await asyncio.to_thread(artifact_digest,candidate.source_dir)
        if digest!=release.get('artifact_digest'):raise ValueError('release artifact changed; build and verify a new release')
        self.sup.validate_resources(candidate.manifest,candidate.app_id,principal)
        for binding,items in candidate.migrations.items():
            location=self.sup.database_location(candidate.app_id,candidate.manifest,candidate.manifest.databases[binding].database_id)
            await self.sup.dbservice.control(dict(t='migrate',app_id=location[0],database_id=location[1],migrations=[m.to_wire() for m in items],dry_run=True))

    async def check(self,candidate,checks,progress):
        results=[]
        for check in checks:
            progress('GET '+check['path'])
            started=time.monotonic()
            try:
                meta,_=await asyncio.wait_for(self.sup.forward(candidate,uuid.uuid4().hex,dict(method='GET',url='http://'+candidate.manifest.name+check['path'],headers=[]),b'',collect=True),timeout=self.sup.limits.invocation_deadline)
                status=(meta.get('response') or {}).get('status')
            except (TimeoutError,ValueError,ConnectionError,OSError):
                status=None
            result=dict(path=check['path'],expected=check['status'],status=status,ok=status==check['status'],duration_ms=round((time.monotonic()-started)*1000,2))
            results.append(result)
            if not result['ok']:return results
        return results

    async def verify(self,release,request,progress):
        principal=request.get('_principal')
        async with self.sup.deploy_lock:
            current=self.active(release['app']);candidate=self.candidate(release,current)
            await self.preflight(release,candidate,principal)
            is_active=candidate.version==current.version
            try:
                if not is_active:await candidate.start()
                results=await self.check(current if is_active else candidate,release['checks'],progress)
            finally:
                if not is_active:await candidate.stop()
            if not all(r['ok'] for r in results):
                self.store.transition(release['id'],'failed',principal or 'operator',check_results=results,error='Readiness check failed; the active version was unchanged.')
                raise ValueError('Readiness check failed; the active version was unchanged.')
            self.store.transition(release['id'],'healthy' if candidate.version==current.version else 'verified',principal or 'operator',check_results=results,verified_version=current.version,verified_secrets=self.secret_revision(current),error=None)
            return dict(release=release['id'],version=candidate.version,verified=True)

    async def schemas(self,dep):
        states={}
        for binding,spec in dep.manifest.databases.items():
            resource=self.sup.resource_location(dep,'database',spec.database_id)
            meta=await self.sup.dbservice.control(dict(t='schema_state',app_id=resource['storage_app'],database_id=resource['storage_key']))
            states[resource['id']]=meta['state']
        return states

    async def rollback_blockers(self,release,current):
        if release.get('schema_before')!=await self.schemas(current):return ['Database schema or migration ledger changed; a code rollback requires a compatibility review.']
        previous=self.sup._load_deployment(dict(app_id=current.app_id,version=release['previous_version'],kind='build'))
        if current.manifest.databases!=previous.manifest.databases:return ['Database bindings or migration declarations changed; review compatibility before rollback.']
        if {k:(v.namespace_id,v.class_target) for k,v in current.manifest.durable_objects.items()}!={k:(v.namespace_id,v.class_target) for k,v in previous.manifest.durable_objects.items()}:return ['Kura bindings changed; review compatibility before rollback.']
        self.sup.validate_resources(previous.manifest,previous.app_id)
        return []

    async def promote(self,release,request,progress):
        principal=request.get('_principal');app=release['app']
        async with self.sup.deploy_lock:
            self.permissions(principal,app,'promote');current=self.active(app)
            if current.version!=request['expected_version'] or release.get('verified_version')!=current.version:raise ValueError('active version changed; verify again before promotion')
            if release.get('verified_secrets')!=self.secret_revision(current):raise ValueError('secrets changed; verify again before promotion')
            if release['version']==current.version:raise ValueError('this release is already active')
            candidate=self.candidate(release,current);await self.preflight(release,candidate,principal)
            before=await self.schemas(current)
            state=self.store.transition(release['id'],'promoting',principal or 'operator',previous_version=current.version,schema_before=before,promoted_at=time.time())
            await self.sup.activate(candidate,progress)
            results=await self.check(candidate,release['checks'],progress)
            blockers=await self.rollback_blockers(state,candidate)
            if not all(r['ok'] for r in results):
                if not blockers:
                    previous=self.sup._load_deployment(dict(app_id=current.app_id,version=current.version,kind='build'))
                    await self.sup.activate(previous,progress)
                    self.store.transition(release['id'],'rolled_back',principal or 'operator',check_results=results,error='Post-promotion check failed; previous code restored. Data was retained.')
                else:self.store.transition(release['id'],'unhealthy',principal or 'operator',check_results=results,rollback_blockers=blockers,error='Post-promotion check failed; database compatibility blocks automatic rollback.')
                raise ValueError('Post-promotion check failed; inspect release status and compatibility details.')
            self.advance_workspace(current,candidate.version)
            self.store.transition(release['id'],'healthy',principal or 'operator',check_results=results,rollback_blockers=blockers,error=None)
            return dict(release=release['id'],version=candidate.version,previous_version=current.version)

    def advance_workspace(self,old,version):
        from ._workspace import Workspace
        workspace=Workspace(self.sup.data.root/'workspaces'/old.app_id)
        if workspace.exists and workspace.base_version==old.version:
            workspace.set_base(version)  # Preserve every saved editor change.

    async def rollback(self,release,request,progress):
        principal=request.get('_principal');app=release['app']
        async with self.sup.deploy_lock:
            self.permissions(principal,app,'rollback');current=self.active(app)
            if current.version!=request['expected_version'] or current.version!=release['version']:raise ValueError('active version changed; refresh before rollback')
            blockers=await self.rollback_blockers(release,current)
            if blockers:
                self.store.transition(release['id'],'healthy' if release['status']=='healthy' else 'unhealthy',principal or 'operator',rollback_blockers=blockers,error=None)
                raise ValueError(blockers[0])
            previous=self.sup._load_deployment(dict(app_id=current.app_id,version=release['previous_version'],kind='build'))
            self.sup.validate_resources(previous.manifest,previous.app_id,principal)
            await self.sup.activate(previous,progress)
            self.advance_workspace(current,previous.version)
            self.store.transition(release['id'],'rolled_back',principal or 'operator',error=None)
            return dict(release=release['id'],version=previous.version)
