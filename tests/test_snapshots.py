import base64
import pytest
from conftest import run_cli,wait_for
from hoshiko.cli import management_request,ManagementClientError


@pytest.fixture
def snapshot_api(servers,tmp_path):
    data=tmp_path/'data';servers(['serve','--data-dir',str(data)]).start()
    app=tmp_path/'app';app.mkdir();(app/'hoshi.toml').write_text('name="snapshot-demo"\nentrypoint="app:fetch"\n[databases.DB]\ndatabase_id="ledger"\n[[buckets]]\nbinding="FILES"\nbucket="evidence"\n')
    (app/'requirements.lock').write_text('');(app/'app.py').write_text('from hoshiko import Response\nasync def fetch(request,env):return Response.text("ok")\n')
    result=run_cli('deploy',str(app),'--data-dir',str(data),'--no-index');assert result.returncode==0,result.stderr
    def op(operation,**fields):return management_request(data,dict(op=operation,**fields))
    def call(action='list',**fields):return op('developer_manage',app='snapshot-demo',feature='snapshots',action=action,**fields)
    def done(result):
        job=wait_for(lambda:(row if (row:=op('job_poll',id=result['job']))['done'] else None),timeout=60)
        assert job['ok'],job.get('error');return job['result']
    yield op,call,done


def test_database_snapshot_copy_and_guarded_restore_preserve_data(snapshot_api):
    op,call,done=snapshot_api
    resource=op('catalog_manage',kind='database')['items'][0]
    op('db_execute',app='snapshot-demo',database='DB',sql="CREATE TABLE records(value TEXT); INSERT INTO records VALUES ('original');")
    snapshot=done(call('create',id=resource['id']))
    op('db_execute',app='snapshot-demo',database='DB',sql="UPDATE records SET value='new';")
    restored=done(call('restore_copy',snapshot_id=snapshot['id'],name='restore-review'))
    assert restored['resource']['id']!=resource['id'] and restored['resource']['bindings']==[]
    rows=op('resource_explore',id=restored['resource']['id'],action='query',sql='SELECT value FROM records')['results'][0]['rows']
    assert rows==[{'value':'original'}]
    plan=done(call('prepare_restore',snapshot_id=snapshot['id']))
    op('db_execute',app='snapshot-demo',database='DB',sql="UPDATE records SET value='changed-after-plan';")
    # A changed live revision must not be overwritten by an old confirmation.
    result=call('restore',plan_id=plan['id'],confirmation=resource['id'])
    job=wait_for(lambda:(v if (v:=op('job_poll',id=result['job']))['done'] else None))
    assert not job['ok']
    assert op('db_execute',app='snapshot-demo',database='DB',sql='SELECT value FROM records')['results'][0]['rows']==[{'value':'changed-after-plan'}]
    plan=done(call('prepare_restore',snapshot_id=snapshot['id']))
    done(call('restore',plan_id=plan['id'],confirmation=resource['id']))
    assert op('db_execute',app='snapshot-demo',database='DB',sql='SELECT value FROM records')['results'][0]['rows']==[{'value':'original'}]


def test_bucket_snapshot_copy_preserves_bytes_metadata_and_paths(snapshot_api):
    op,call,done=snapshot_api
    resource=op('catalog_manage',kind='bucket')['items'][0];payload=b'\x00binary\xff'
    op('resource_explore',id=resource['id'],action='put',args={'key':'nested/evidence.bin','custom_metadata':{'case':'123'}},body_base64=base64.b64encode(payload).decode())
    snap=done(call('create',id=resource['id']));copy=done(call('restore_copy',snapshot_id=snap['id'],name='review-evidence'))['resource']
    value=op('resource_explore',id=copy['id'],action='get',args={'key':'nested/evidence.bin'})
    assert base64.b64decode(value['body_base64'])==payload
    assert value['object']['custom_metadata']=={'case':'123'}
    assert len(call(id=resource['id'])['items'])==1


def test_snapshot_restore_and_schedules_require_resource_administration(snapshot_api):
    op,call,done=snapshot_api;resource=op('catalog_manage',kind='database')['items'][0]
    snap=done(call('create',id=resource['id']))
    op('access_manage',action='set',principal='user:reader',policy={'snapshot-demo':['read']})
    assert call(id=resource['id'],_principal='user:reader')['items']
    with pytest.raises(ManagementClientError,match='permission denied'):call('restore_copy',snapshot_id=snap['id'],name='forbidden',_principal='user:reader')
    with pytest.raises(ManagementClientError):call('schedule',id=resource['id'],interval_hours=0,retain=3)
    schedule=call('schedule',id=resource['id'],interval_hours=24,retain=3)
    assert schedule['interval_hours']==24 and schedule['retain']==3


def test_unbound_resource_snapshots_use_resource_grants_without_app_access(snapshot_api):
    op,_,_=snapshot_api
    resource=op('catalog_manage',action='create',kind='bucket',name='standalone-evidence')
    op('access_manage',action='set',principal='user:backup-admin',policy={})
    op('catalog_manage',action='grant',id=resource['id'],principal='user:backup-admin',mode='admin')
    result=op('developer_manage',feature='snapshots',action='create',id=resource['id'],_principal='user:backup-admin')
    job=wait_for(lambda:(row if (row:=op('job_poll',id=result['job'],_principal='user:backup-admin'))['done'] else None))
    assert job['ok'],job.get('error')
    page=op('developer_manage',feature='snapshots',action='list',id=resource['id'],_principal='user:backup-admin')
    assert page['items'][0]['status']=='ready'
