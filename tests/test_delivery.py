import subprocess
import pytest
from test_releases import release_app,source
from hoshiko.cli import ManagementClientError


def git(project,*args):
    result=subprocess.run(['git','-C',str(project),*args],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    return result.stdout.strip()


def repository(app):
    git(app.project,'init','-b','main');git(app.project,'add','.')
    git(app.project,'-c','user.name=QA','-c','user.email=qa@example.test','commit','-m','base')
    (app.project/'app.py').write_text(source('git-v2'));git(app.project,'add','app.py')
    git(app.project,'-c','user.name=QA','-c','user.email=qa@example.test','commit','-m','reviewed')
    commit=git(app.project,'rev-parse','HEAD');(app.project/'app.py').write_text(source('uncommitted-do-not-build'))
    return commit


def test_git_builds_pinned_commit_not_dirty_checkout_and_is_idempotent(release_app):
    a=release_app;commit=repository(a)
    def call(action,**fields):return a.op('developer_manage',app='release-demo',feature='git',action=action,**fields)
    call('configure',repository=str(a.project),branch='main',project_dir='.',enable_previews=True,require_tests=False)
    result=call('deliver',commit=commit,branch='main',expected_version=1,delivery_id='build-1')
    job=a.successful(result);built=job['result'];assert a.active()==1
    release=a.release('get',id=built['release'])
    diff=json_dump(release['changes'])
    assert 'git-v2' in diff and 'uncommitted-do-not-build' not in diff
    again=call('deliver',commit=commit,branch='main',expected_version=1,delivery_id='build-1')
    assert again['run']==result['run']
    with pytest.raises(ManagementClientError):call('deliver',commit='0'*40,branch='main',expected_version=1,delivery_id='build-1')
    run=call('get',id=result['run']);assert run['status']=='succeeded' and run['commit']==commit
    assert 'HOSHIKO_TOKEN' in call('workflow')['content']


def json_dump(value):
    import json
    return json.dumps(value)


def test_pr_delivery_creates_isolated_preview_and_checks_commit(release_app):
    a=release_app;commit=repository(a);git(a.project,'update-ref','refs/pull/4/head',commit)
    def call(action,**fields):return a.op('developer_manage',app='release-demo',feature='git',action=action,**fields)
    call('configure',repository=str(a.project),branch='main',project_dir='.',enable_previews=True,require_tests=False)
    result=a.successful(call('deliver',commit=commit,pull_request=4,expected_version=1,delivery_id='pr-4'))['result']
    assert result['preview']=='release-demo--pr-4' and a.active()==1
    assert a.server.json('GET','/',headers={'host':result['preview']+'.localhost'})[2]=={'version':'git-v2'}
    bad=call('deliver',commit='0'*40,pull_request=4,expected_version=1,delivery_id='wrong-commit')
    assert not a.job(bad)['ok']


def test_git_configuration_and_delivery_permissions_are_separate(release_app):
    a=release_app;commit=repository(a)
    a.op('access_manage',action='set',principal='user:reader',policy={'release-demo':['read']})
    def call(action,**fields):return a.op('developer_manage',app='release-demo',feature='git',action=action,**fields)
    with pytest.raises(ManagementClientError,match='permission denied'):call('configure',repository=str(a.project),branch='main',_principal='user:reader')
    call('configure',repository=str(a.project),branch='main')
    with pytest.raises(ManagementClientError,match='permission denied'):call('deliver',commit=commit,expected_version=1,_principal='user:reader')
    for url in ('https://token:password@example.com/private.git','http://example.com/repo.git','-c core.sshCommand=evil'):
        with pytest.raises(ManagementClientError):call('configure',repository=url,branch='main')


def test_ci_cli_configures_connection_and_exports_workflow(release_app,tmp_path):
    from conftest import run_cli
    a=release_app;repository(a)
    result=run_cli('ci','configure','--app','release-demo','--repository',str(a.project),'--branch','main','--data-dir',str(a.data))
    assert result.returncode==0,result.stderr
    output=tmp_path/'hoshiko.yml'
    result=run_cli('ci','workflow','--app','release-demo','--output',str(output),'--data-dir',str(a.data))
    assert result.returncode==0,result.stderr
    assert 'HOSHIKO_TOKEN' in output.read_text() and 'pull_request_target' not in output.read_text()
