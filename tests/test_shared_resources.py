"""Real supervisor proof: one independent DB, two apps, enforced read-only access."""
import base64
from conftest import run_cli,wait_for
from hoshiko.cli import management_request,ManagementClientError
import pytest

APP='''from hoshiko import Response
async def fetch(request,env):
    if request.method=='PUT':
        await env.DB.prepare("INSERT INTO entries(value) VALUES(?)").bind(request.text()).run()
    return Response.json((await env.DB.prepare("SELECT value FROM entries ORDER BY value").all()).results)
'''


def test_shared_database_explorer_and_grants_persist_across_restart(servers,tmp_path):
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    def call(op,**fields):return management_request(data,dict(op=op,**fields))
    db=call('catalog_manage',action='create',kind='database',name='Shared customers')
    call('resource_explore',id=db['id'],action='query',sql='CREATE TABLE entries(value TEXT)',read_only=False)
    for name,mode in [('alpha','write'),('beta','read')]:
        call('catalog_manage',action='grant',id=db['id'],principal='app:'+name,mode=mode)
        path=tmp_path/name;path.mkdir();(path/'app.py').write_text(APP);(path/'requirements.lock').write_text('')
        (path/'hoshi.toml').write_text(f'name="{name}"\nentrypoint="app:fetch"\n[databases.DB]\ndatabase_id="{db["id"]}"\n')
        deployed=run_cli('deploy',str(path),'--data-dir',str(data),'--no-index');assert deployed.returncode==0,deployed.stderr
    assert server.json('PUT','/',headers={'host':'alpha.localhost'},body=b'visible-to-both')[0]==200
    assert server.json('GET','/',headers={'host':'beta.localhost'})[2]==[{'value':'visible-to-both'}]
    assert server.json('PUT','/',headers={'host':'beta.localhost'},body=b'forbidden')[0]>=400
    schema=call('resource_explore',id=db['id'],action='schema')
    assert [r['name'] for r in schema['items']]==['entries']
    rows=call('resource_explore',id=db['id'],action='rows',table='entries',limit=1)
    assert rows['items']==[{'value':'visible-to-both'}]
    principal='user:limited'
    call('access_manage',action='set',principal=principal,policy={'alpha':['read','settings','storage']})
    private=call('catalog_manage',action='create',kind='bucket',name='Private beta files')
    call('catalog_manage',action='grant',id=private['id'],principal='app:beta',mode='write')
    snap=call('configuration_get',_principal=principal,app='alpha')
    snap['configuration']['r2_buckets']=[dict(binding='STOLEN',bucket_name=private['id'])]
    with pytest.raises(ManagementClientError,match='permission denied'):
        call('configuration_deploy',_principal=principal,app='alpha',version=snap['version'],configuration=snap['configuration'])
    assert call('catalog_manage',_principal=principal)['items'][0]['id']==db['id']
    call('catalog_manage',action='grant',id=db['id'],principal='user:reader',mode='read')
    assert call('resource_explore',_principal='user:reader',id=db['id'],action='query',sql='SELECT value FROM entries')['results'][0]['rows']==rows['items']
    with pytest.raises(ManagementClientError,match='read-only'):
        call('resource_explore',_principal='user:reader',id=db['id'],action='query',sql='DELETE FROM entries')
    server.stop();server=servers(['serve','--data-dir',str(data)]).start()
    assert server.json('GET','/',headers={'host':'beta.localhost'})[2]==rows['items']
    assert call('catalog_manage',action='get',id=db['id'])['name']=='Shared customers'
