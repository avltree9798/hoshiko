"""API-first release acceptance: build, verify, promote, preserve, recover."""
import json
from types import SimpleNamespace

import pytest

from conftest import run_cli, wait_for
from hoshiko.cli import ManagementClientError, management_request


def source(version, health=200):
    return f'''from hoshiko import Response
async def fetch(request,env):
    if request.path=='/health':return Response.text('ready',status={health})
    return Response.json({{'version':{version!r}}})
'''


@pytest.fixture
def release_app(servers,tmp_path):
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    project=tmp_path/'project';project.mkdir()
    (project/'app.py').write_text(source('v1'))
    (project/'requirements.lock').write_text('')
    (project/'hoshi.toml').write_text('name="release-demo"\nentrypoint="app:fetch"\n')
    deployed=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index')
    assert deployed.returncode==0,deployed.stderr
    def op(operation,**fields):return management_request(data,dict(op=operation,**fields))
    def release(action='list',**fields):return op('release_manage',app='release-demo',action=action,**fields)
    def job(result):
        done=wait_for(lambda:(row if (row:=op('job_poll',id=result['job']))['done'] else None),timeout=120)
        return done
    def successful(result):
        row=job(result);assert row['ok'],row.get('error');return row
    def edit(content):return op('workspace_write',app='release-demo',path='app.py',content=content)
    def active():return next(a['version'] for a in op('status')['apps'] if a['name']=='release-demo')
    def create(**fields):return release('create',name=fields.pop('name','v1.1.0'),checks=fields.pop('checks',[dict(path='/health',status=200)]),**fields)
    yield SimpleNamespace(data=data,server=server,servers=servers,project=project,op=op,release=release,job=job,successful=successful,edit=edit,active=active,create=create)


def test_release_build_verify_promote_and_rollback_reuse_frozen_artifact(release_app):
    a=release_app
    draft=a.create(notes='A reviewed update',commit='abc1234')
    assert draft['status']=='draft' and draft['base_version']==1 and draft['version'] is None
    a.edit(source('v2'))
    a.successful(a.release('build',id=draft['id']))
    built=a.release('get',id=draft['id'])
    assert built['version']>1 and a.active()==1
    assert a.server.json('GET','/',headers={'host':'release-demo.localhost'})[2]=={'version':'v1'}
    # Later editor changes must not change a release's frozen source snapshot.
    a.edit(source('v3-unreviewed'))
    a.successful(a.release('verify',id=draft['id']))
    assert a.active()==1
    detail=a.release('get',id=draft['id'])
    assert detail['status']=='verified' and detail['changes'] and detail['events']
    a.successful(a.release('promote',id=draft['id'],expected_version=1))
    assert a.active()==built['version']
    assert a.server.json('GET','/',headers={'host':'release-demo.localhost'})[2]=={'version':'v2'}
    detail=a.release('get',id=draft['id'])
    assert detail['status']=='healthy' and detail['previous_version']==1
    a.successful(a.release('rollback',id=draft['id'],expected_version=built['version']))
    assert a.active()==1 and a.release('get',id=draft['id'])['status']=='rolled_back'


def test_failed_readiness_blocks_promotion_and_preserves_live_version(release_app):
    a=release_app;draft=a.create();a.edit(source('broken',500))
    a.successful(a.release('build',id=draft['id']))
    assert not a.job(a.release('verify',id=draft['id']))['ok']
    assert a.release('get',id=draft['id'])['status']!='verified'
    with pytest.raises(ManagementClientError):
        result=a.release('promote',id=draft['id'],expected_version=1)
        row=a.job(result)
        if not row['ok']:raise ManagementClientError(row.get('error','promotion refused'))
    assert a.active()==1


def test_release_promotion_requires_current_expected_version(release_app):
    a=release_app;draft=a.create();a.edit(source('v2'))
    a.successful(a.release('build',id=draft['id']));a.successful(a.release('verify',id=draft['id']))
    with pytest.raises(ManagementClientError):
        result=a.release('promote',id=draft['id'],expected_version=999)
        row=a.job(result)
        if not row['ok']:raise ManagementClientError(row.get('error','stale promotion refused'))
    assert a.active()==1


def test_release_catalog_survives_restart_and_never_serializes_secret_values(release_app):
    a=release_app
    secret='dummy-release-secret-not-for-output'
    a.op('secret_put',app='release-demo',name='ACCESS_KEY',value=secret)
    draft=a.create(notes='Persistent release')
    assert secret not in json.dumps(a.release('get',id=draft['id']))
    a.server.stop();a.server=a.servers(['serve','--data-dir',str(a.data)]).start()
    detail=a.release('get',id=draft['id'])
    assert detail['name']=='v1.1.0' and detail['notes']=='Persistent release'
    assert any(r['id']==draft['id'] for r in a.release()['items'])
    assert secret not in json.dumps(detail)


def test_release_management_enforces_read_deploy_and_invoke_permissions(release_app):
    a=release_app
    a.op('access_manage',action='set',principal='user:reader',policy={'release-demo':['read']})
    a.op('access_manage',action='set',principal='user:deployer',policy={'release-demo':['read','deploy']})
    draft=a.create()
    assert a.release('get',id=draft['id'],_principal='user:reader')['id']==draft['id']
    with pytest.raises(ManagementClientError,match='permission denied'):
        a.create(name='forbidden',_principal='user:reader')
    for action in ('verify','promote'):
        with pytest.raises(ManagementClientError,match='permission denied'):
            a.release(action,id=draft['id'],expected_version=1,_principal='user:deployer')


def test_release_checks_reject_external_targets_and_header_injection(release_app):
    a=release_app
    assert a.create(name='valid-check')['id']
    for path in ('https://example.com/health','//example.com/health','/health\r\nHost: example.com','/health#fragment'):
        with pytest.raises(ManagementClientError):a.create(checks=[dict(path=path,status=200)])


def test_schema_changing_release_cannot_automatically_rollback(release_app):
    a=release_app
    # First establish a database owner through a normal deployment.
    (a.project/'migrations').mkdir();(a.project/'migrations'/'0001_create.sql').write_text('CREATE TABLE records(id INTEGER PRIMARY KEY);')
    manifest='name="release-demo"\nentrypoint="app:fetch"\n[databases.DB]\ndatabase_id="ledger"\nmigrations="migrations"\n'
    (a.project/'hoshi.toml').write_text(manifest)
    deployed=run_cli('deploy',str(a.project),'--data-dir',str(a.data),'--no-index');assert deployed.returncode==0,deployed.stderr
    base=a.active();draft=a.create()
    a.op('workspace_write',app='release-demo',path='migrations/0002_change.sql',content='ALTER TABLE records ADD COLUMN value TEXT;')
    a.successful(a.release('build',id=draft['id']));a.successful(a.release('verify',id=draft['id']))
    a.successful(a.release('promote',id=draft['id'],expected_version=base));current=a.active()
    with pytest.raises(ManagementClientError):
        result=a.release('rollback',id=draft['id'],expected_version=current)
        row=a.job(result)
        if not row['ok']:raise ManagementClientError(row.get('error','schema rollback refused'))
    assert a.active()==current


def test_secret_rotation_requires_fresh_verification_and_active_recheck(release_app):
    a=release_app;draft=a.create();a.edit(source('v2'))
    a.successful(a.release('build',id=draft['id']));a.successful(a.release('verify',id=draft['id']))
    a.op('secret_put',app='release-demo',name='TOKEN',value='dummy-rotated-token')
    assert not a.job(a.release('promote',id=draft['id'],expected_version=1))['ok']
    assert a.active()==1
    a.successful(a.release('verify',id=draft['id']))
    a.successful(a.release('promote',id=draft['id'],expected_version=1))
    a.successful(a.release('verify',id=draft['id']))
    detail=a.release('get',id=draft['id'])
    assert detail['status']=='healthy' and detail['can_rollback']
    assert any(f['path']=='app.py' for f in detail['changes']['files'])


def test_post_promotion_failed_health_restores_previous_code(release_app):
    a=release_app
    # A file persists outside worker lifetimes: verification succeeds once,
    # the same frozen candidate fails its next check after promotion.
    marker=str(a.data/'release-check-once')
    a.edit(f'''from pathlib import Path
from hoshiko import Response
async def fetch(request,env):
    if request.path=='/health':
        marker=Path({marker!r})
        if marker.exists():return Response.text('unhealthy',status=503)
        marker.write_text('checked')
        return Response.text('ready')
    return Response.text('candidate')
''')
    draft=a.create();a.successful(a.release('build',id=draft['id']))
    a.successful(a.release('verify',id=draft['id']))
    assert not a.job(a.release('promote',id=draft['id'],expected_version=1))['ok']
    assert a.active()==1
    assert a.release('get',id=draft['id'])['status']=='rolled_back'


def test_release_cli_creates_and_lists_drafts(release_app):
    a=release_app
    created=run_cli('releases','create','--app','release-demo','--name','cli-v2','--notes','CLI draft','--data-dir',str(a.data))
    assert created.returncode==0,created.stderr
    draft=json.loads(created.stdout)
    listed=run_cli('releases','list','--app','release-demo','--data-dir',str(a.data))
    assert listed.returncode==0,listed.stderr
    assert json.loads(listed.stdout)['items'][0]['id']==draft['id']
