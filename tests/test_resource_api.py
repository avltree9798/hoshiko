"""Independent resources remain explorable without any running application."""
import asyncio
import sqlite3
from types import SimpleNamespace
import pytest
from hoshiko._catalog import ResourceCatalog
from hoshiko._resource_api import ResourceAPI
from hoshiko._resources import ResourceStore
from hoshiko._access import AccessStore,AccessDenied

@pytest.fixture
def api(tmp_path):
    conn=sqlite3.connect(':memory:',autocommit=True)
    store=ResourceStore(tmp_path)
    sup=SimpleNamespace(catalog=ResourceCatalog(conn),access=AccessStore(conn),resources=store,queue_wakeup=asyncio.Event())
    yield ResourceAPI(sup)
    store.close();conn.close()

def call(api,op='catalog_manage',**req):return asyncio.run(api.call(op,req))

def test_unbound_resource_crud_and_pagination(api):
    first=call(api,action='create',kind='bucket',name='Evidence')
    second=call(api,action='create',kind='store',name='Indicators')
    page=call(api,limit=1)
    assert page['has_more'] and len(page['items'])==1
    assert {page['items'][0]['id'],call(api,cursor=page['cursor'],limit=1)['items'][0]['id']}=={first['id'],second['id']}
    assert call(api,action='get',id=first['id'])['bindings']==[]
    call(api,'resource_explore',id=first['id'],action='put',args={'key':'case.json'},body_base64='e30=')
    assert call(api,'resource_explore',id=first['id'],action='list')['items'][0]['key']=='case.json'
    call(api,'resource_explore',id=first['id'],action='delete',args={'key':'case.json'})
    assert call(api,'resource_explore',id=first['id'],action='list')['items']==[]


def test_resources_fail_closed_and_filter_catalog(api):
    r=call(api,action='create',kind='store',name='Private')
    assert call(api,_principal='user:reader')['items']==[]
    with pytest.raises(AccessDenied):call(api,'resource_explore',_principal='user:reader',id=r['id'])
    call(api,action='grant',id=r['id'],principal='user:reader',mode='read')
    assert call(api,_principal='user:reader')['items'][0]['id']==r['id']
    assert call(api,'resource_explore',_principal='user:reader',id=r['id'])['items']==[]
    with pytest.raises(AccessDenied):call(api,'resource_explore',_principal='user:reader',id=r['id'],action='put',args={'key':'x'},body_base64='eA==')
    with pytest.raises(AccessDenied):call(api,action='grant',_principal='user:reader',id=r['id'],principal='user:reader',mode='admin')


def test_bucket_directory_listing_groups_prefixes_and_paginates(api):
    bucket=call(api,action='create',kind='bucket',name='Evidence')
    for key in ('attachments/a.txt','attachments/b.txt','reports/nested/c.txt','reports/summary.txt','root.txt'):
        call(api,'resource_explore',id=bucket['id'],action='put',args={'key':key},body_base64='eA==')
    first=call(api,'resource_explore',id=bucket['id'],action='list',delimiter='/',limit=1)
    assert first['folders']==['attachments/'] and first['items']==[] and first['has_more']
    second=call(api,'resource_explore',id=bucket['id'],action='list',delimiter='/',limit=1,cursor=first['cursor'])
    assert second['folders']==['reports/'] and second['has_more']
    last=call(api,'resource_explore',id=bucket['id'],action='list',delimiter='/',limit=1,cursor=second['cursor'])
    assert last['folders']==[] and [item['key'] for item in last['items']]==['root.txt'] and not last['has_more']
    nested=call(api,'resource_explore',id=bucket['id'],action='list',prefix='reports/',delimiter='/')
    assert nested['folders']==['reports/nested/'] and [item['key'] for item in nested['items']]==['reports/summary.txt']
    flat=call(api,'resource_explore',id=bucket['id'],action='list')
    assert len(flat['items'])==5
