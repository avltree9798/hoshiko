import json
from conftest import run_cli


def test_resources_cli_manages_unbound_resources(servers,tmp_path):
    data=tmp_path/'data';servers(['serve','--data-dir',str(data)]).start()
    def cli(*args):return run_cli('resources',*args,'--data-dir',str(data))
    created=cli('create','bucket','Evidence');assert created.returncode==0,created.stderr
    resource=json.loads(created.stdout)
    listed=cli('list','--kind','bucket');assert listed.returncode==0,listed.stderr
    assert json.loads(listed.stdout)['items'][0]['id']==resource['id']
    granted=cli('grant',resource['id'],'user:reader','read');assert granted.returncode==0,granted.stderr
    retired=cli('retire',resource['id'],'--yes');assert retired.returncode==0,retired.stderr
    assert json.loads(retired.stdout)['data_retained']


def test_resource_bearer_api_has_job_polling(servers,tmp_path):
    import pytest
    from hoshiko.cli import management_request
    from hoshiko._remote import Remote,RemoteError
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data),'--admin','127.0.0.1:0']).start()
    token=management_request(data,{'op':'token_create','name':'resource-cli'})['token']
    remote=Remote(server.admin_url,token)
    resource=remote.request({'op':'catalog_manage','action':'create','kind':'store','name':'Lookup'})
    assert remote.request({'op':'catalog_manage'})['items'][0]['id']==resource['id']
    with pytest.raises(RemoteError,match='no such job'):
        remote.request({'op':'job_poll','id':'not-a-job'})


def test_cli_binding_waits_for_activation_and_detaches_without_deleting(servers,tmp_path):
    data=tmp_path/'data';servers(['serve','--data-dir',str(data)]).start()
    project=tmp_path/'app';project.mkdir()
    (project/'requirements.lock').write_text('')
    (project/'app.py').write_text('from hoshiko import Response\nasync def fetch(request,env):return Response.text("ok")\n')
    (project/'hoshi.toml').write_text('name="sample"\nentrypoint="app:fetch"\n')
    deployed=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index');assert deployed.returncode==0,deployed.stderr
    def cli(*args):return run_cli('resources',*args,'--data-dir',str(data))
    resource=json.loads(cli('create','bucket','Shared').stdout)
    attached=cli('bind',resource['id'],'--app','sample','--binding','FILES','--version','1')
    assert attached.returncode==0,attached.stderr
    assert json.loads(attached.stdout)['version']==2
    assert json.loads(cli('get',resource['id']).stdout)['bindings'][0]['alias']=='FILES'
    detached=cli('detach',resource['id'],'--app','sample','--binding','FILES','--version','2')
    assert detached.returncode==0,detached.stderr
    assert json.loads(detached.stdout)['version']==3
    assert json.loads(cli('get',resource['id']).stdout)['bindings']==[]
