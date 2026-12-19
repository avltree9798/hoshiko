import sqlite3

import pytest

from hoshiko._access import AccessStore,AccessDenied


def test_grants_are_persistent_app_scoped_and_fail_closed():
    conn=sqlite3.connect(':memory:',autocommit=True)
    access=AccessStore(conn)
    access.set('user:2',{'notes':['read'],'shop':['read','deploy']})
    assert access.allowed('user:2','notes','read')
    assert not access.allowed('user:2','notes','deploy')
    assert not access.allowed('user:2','other','read')
    assert AccessStore(conn).allowed('user:2','shop','deploy')
    with pytest.raises(AccessDenied): access.require('user:2','notes','secrets')
    with pytest.raises(ValueError): access.set('user:2',{'notes':['unknown']})
    access.set('token:viewer',{'*':['read']})
    assert access.allowed('token:viewer','notes','read')
    assert not access.allowed('token:viewer','notes','invoke')
    assert access.allowed(None,'anything','admin')
    assert not access.allowed('user:new','anything','admin')


def test_scoped_token_can_read_only_its_app_and_cannot_deploy(servers,tmp_path):
    import json
    from conftest import copy_app,run_cli
    from hoshiko.cli import management_request
    from test_admin import _call
    data=tmp_path/'data';s=servers(['serve','--data-dir',str(data),'--admin','127.0.0.1:0']).start()
    for source,name in (('lab','first'),('lab','second')):
        project=copy_app(source,tmp_path/name)
        manifest=project/'hoshi.toml';manifest.write_text(manifest.read_text().replace('name = "lab"',f'name = "{name}"'))
        assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    token=management_request(data,{'op':'token_create','name':'read-first','policy':{'first':['read']}})['token']
    status,_,body=_call(s.admin_url,'GET','/api/status',token=token)
    assert status==200 and [a['name'] for a in json.loads(body)['apps']]==['first']
    assert _call(s.admin_url,'GET','/api/configuration?app=first',token=token)[0]==200
    assert _call(s.admin_url,'GET','/api/configuration?app=second',token=token)[0]==403
    assert _call(s.admin_url,'PUT','/api/secrets',token=token,body={'app':'first','name':'TOKEN','value':'x'})[0]==403


def test_invalid_token_policy_does_not_create_privileged_token(servers,tmp_path):
    from hoshiko.cli import management_request,ManagementClientError
    data=tmp_path/'data';servers(['serve','--data-dir',str(data)]).start()
    with pytest.raises(ManagementClientError):
        management_request(data,{'op':'token_create','name':'invalid-scope','policy':{'app':['unknown']}})
    assert not any(token['name']=='invalid-scope' for token in management_request(data,{'op':'token_list'})['tokens'])


def test_token_platform_http_api_respects_capabilities_and_rejects_identity_spoofing(servers,tmp_path):
    import json
    from conftest import copy_app,run_cli
    from hoshiko.cli import management_request
    from test_admin import _call
    data=tmp_path/'data';s=servers(['serve','--data-dir',str(data),'--admin','127.0.0.1:0']).start()
    project=copy_app('features',tmp_path/'features')
    assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    token=management_request(data,{'op':'token_create','name':'viewer','policy':{'features':['read']}})['token']
    payload={'app':'features','kind':'store','binding':'CACHE','action':'list','args':{}}
    status,_,body=_call(s.admin_url,'POST','/api/platform/resources',token=token,body=payload)
    assert status==200 and json.loads(body)['items']==[]
    assert _call(s.admin_url,'POST','/api/platform/resources',token=token,body=dict(payload,action='put',args={'key':'x'},body_base64='eA=='))[0]==403
    assert _call(s.admin_url,'POST','/api/platform/resources',token=token,body=dict(payload,_principal='owner:1'))[0]==400


def test_scoped_log_reader_does_not_receive_unattributed_or_other_app_events():
    from hoshiko._console_host import LogRing
    ring=LogRing()
    ring.entries.extend([(1,{'app':'first','msg':'allowed'}),(2,{'app':'second','msg':'other'}),(3,{'msg':'unattributed'})])
    assert [entry['msg'] for entry in ring.since(0,'first',strict_app=True)['entries']]==['allowed']
