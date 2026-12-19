import json
import pytest
from test_releases import release_app,source
from conftest import run_cli
from hoshiko.cli import ManagementClientError


def setup_target(a,tmp_path):
    project=tmp_path/'stage';project.mkdir()
    (project/'hoshi.toml').write_text('name="release-stage"\nentrypoint="app:fetch"\n[vars]\nENVIRONMENT="staging"\n[[buckets]]\nbinding="FILES"\nbucket="stage-files"\n')
    (project/'requirements.lock').write_text('');(project/'app.py').write_text(source('stage-v1'))
    result=run_cli('deploy',str(project),'--data-dir',str(a.data),'--no-index');assert result.returncode==0,result.stderr
    return project


def test_environment_promotes_verified_code_and_dependencies_with_target_bindings(release_app,tmp_path):
    a=release_app;setup_target(a,tmp_path)
    a.op('secret_put',app='release-demo',name='SOURCE_ONLY',value='source-secret-private')
    a.op('secret_put',app='release-stage',name='TARGET_ONLY',value='target-secret-private')
    a.edit(source('tested-v2'));draft=a.create();a.successful(a.release('build',id=draft['id']));a.successful(a.release('verify',id=draft['id']))
    def call(action,**fields):return a.op('developer_manage',app='release-demo',feature='environments',action=action,**fields)
    call('set',name='staging',target_app='release-stage')
    plan=call('plan',name='staging',source_release=draft['id'],expected_version=1)
    assert plan['target_app']=='release-stage' and plan['source_release']==draft['id']
    assert 'staging' in plan['target_toml'] and 'stage-files' in plan['target_toml']
    assert 'source-secret-private' not in json.dumps(plan) and 'target-secret-private' not in json.dumps(plan)
    a.edit(source('later-unreviewed-workspace'))
    built=a.successful(call('build',id=plan['id']))['result']
    assert a.active()==1
    release=a.op('release_manage',app='release-stage',action='get',id=built['release'])
    assert release['status']=='ready'
    # The tested virtual environment is reused; no dependency re-resolution.
    source_app=next(app for app in a.op('status')['apps'] if app['name']=='release-demo')
    target_app=next(app for app in a.op('status')['apps'] if app['name']=='release-stage')
    def meta(app,version):
        from hoshiko._storage import DataDir
        return json.loads((DataDir(a.data).deployment_dir(app['app_id'],version)/'deployment.json').read_text())
    assert meta(source_app,draft['version'] if draft['version'] else a.release('get',id=draft['id'])['version'])['python']==meta(target_app,built['version'])['python']
    a.successful(a.op('release_manage',app='release-stage',action='verify',id=built['release']))
    a.successful(a.op('release_manage',app='release-stage',action='promote',id=built['release'],expected_version=1))
    assert a.server.json('GET','/',headers={'host':'release-stage.localhost'})[2]=={'version':'tested-v2'}
    assert a.op('configuration_get',app='release-stage')['configuration']['vars']['ENVIRONMENT']=='staging'
    assert a.op('secret_list',app='release-stage')['secrets']==['TARGET_ONLY']


def test_environment_plan_rejects_untested_artifact_and_stale_target(release_app,tmp_path):
    a=release_app;target=setup_target(a,tmp_path)
    def call(action,**fields):return a.op('developer_manage',app='release-demo',feature='environments',action=action,**fields)
    call('set',name='staging',target_app='release-stage')
    draft=a.create();a.successful(a.release('build',id=draft['id']))
    with pytest.raises(ManagementClientError):call('plan',name='staging',source_release=draft['id'],expected_version=1)
    a.successful(a.release('verify',id=draft['id']))
    plan=call('plan',name='staging',source_release=draft['id'],expected_version=1)
    result=run_cli('deploy',str(target),'--data-dir',str(a.data),'--no-index');assert result.returncode==0,result.stderr
    assert not a.job(call('build',id=plan['id']))['ok']


def test_environment_permissions_apply_to_both_applications(release_app,tmp_path):
    a=release_app;setup_target(a,tmp_path)
    a.op('access_manage',action='set',principal='user:source-deployer',policy={'release-demo':['read','deploy','settings'],'release-stage':['read']})
    with pytest.raises(ManagementClientError,match='permission denied'):
        a.op('developer_manage',app='release-demo',feature='environments',action='set',name='staging',target_app='release-stage',_principal='user:source-deployer')
