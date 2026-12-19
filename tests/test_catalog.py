"""API-first contracts for independent resource identity and attachment grants."""
import sqlite3
import pytest
from hoshiko._catalog import ResourceCatalog
from hoshiko._access import AccessDenied
from hoshiko._manifest import _validate


def manifest(name, **values):
    return _validate(dict(name=name,entrypoint='app:fetch',**values),source='test')


@pytest.fixture
def catalog():
    conn=sqlite3.connect(':memory:',autocommit=True)
    yield ResourceCatalog(conn)
    conn.close()


def test_legacy_adoption_preserves_db_identity_and_explicit_global_sharing(catalog):
    a=manifest('alpha',databases={'DB':{'database_id':'same'}},buckets=[{'binding':'FILES','bucket':'same'}])
    b=manifest('beta',databases={'DB':{'database_id':'same'}},buckets=[{'binding':'FILES','bucket':'same'}])
    catalog.adopt(a,'app-a');catalog.adopt(b,'app-b')
    da=catalog.resolve('alpha','database','same','app-a')
    db=catalog.resolve('beta','database','same','app-b')
    assert da['id']!=db['id']
    assert (da['storage_app'],da['storage_key'])==('app-a','same')
    assert catalog.resolve('alpha','bucket','same','app-a')['id']==catalog.resolve('beta','bucket','same','app-b')['id']


def test_app_settings_cannot_claim_another_resource_or_auto_create(catalog):
    catalog.adopt(manifest('beta',buckets=[{'binding':'FILES','bucket':'private'}]),'app-b')
    bad=manifest('alpha',buckets=[{'binding':'FILES','bucket':'private'}])
    with pytest.raises(AccessDenied):catalog.validate(bad,'app-a','user:editor')
    with pytest.raises(AccessDenied):catalog.validate(manifest('alpha',stores=[{'binding':'KV','id':'new'}]),'app-a','user:editor')


def test_resource_grants_are_explicit_and_shared_database_has_one_locator(catalog):
    r=catalog.create('database','Customers')
    catalog.grant(r['id'],'app:alpha','write');catalog.grant(r['id'],'app:beta','read')
    catalog.grant(r['id'],'user:editor','attach')
    a=manifest('alpha',databases={'DB':{'database_id':r['id']}})
    b=manifest('beta',databases={'CUSTOMERS':{'database_id':r['id']}})
    catalog.validate(a,'app-a','user:editor');catalog.validate(b,'app-b','user:editor')
    catalog.adopt(a,'app-a');catalog.adopt(b,'app-b')
    assert catalog.resolve('alpha','database',r['id'],'app-a')['storage_key']==catalog.resolve('beta','database',r['id'],'app-b')['storage_key']
    catalog.require(r['id'],'app:beta','read')
    with pytest.raises(AccessDenied):catalog.require(r['id'],'app:beta','write')
    with pytest.raises(ValueError,match='bound'):catalog.delete(r['id'])


def test_detached_resource_remains_discoverable_and_delete_checks_dependencies(catalog):
    a=manifest('alpha',stores=[{'binding':'KV','id':'legacy'}]);catalog.adopt(a,'app-a')
    r=catalog.resolve('alpha','store','legacy','app-a')
    catalog.adopt(manifest('alpha'),'app-a')
    assert catalog.get(r['id'])['bindings']==[]
    assert any(item['id']==r['id'] for item in catalog.list())
    catalog.delete(r['id'])
    with pytest.raises(ValueError):catalog.get(r['id'])


def test_read_only_database_authorization_cannot_be_bypassed_by_sql_shape():
    from hoshiko._sql import Authorizer
    conn=sqlite3.connect(':memory:',cached_statements=0)
    conn.executescript('CREATE TABLE entries(value TEXT);INSERT INTO entries VALUES("safe");')
    auth=Authorizer();auth.app_mode=True;auth.read_only=True;conn.set_authorizer(auth)
    assert conn.execute('SELECT value FROM entries').fetchone()==('safe',)
    assert conn.execute('PRAGMA table_info(entries)').fetchone()[1]=='value'
    for sql in ('WITH payload AS (SELECT 1) DELETE FROM entries RETURNING *', 'CREATE TABLE other(value)', 'PRAGMA user_version=7', 'DROP TABLE entries'):
        with pytest.raises(sqlite3.DatabaseError):conn.execute(sql)
    assert conn.execute('SELECT value FROM entries').fetchone()==('safe',)
    conn.close()


def test_shared_database_has_one_migration_authority(catalog):
    a=manifest('alpha',databases={'DB':{'database_id':'legacy','migrations':'migrations'}})
    catalog.adopt(a,'app-a')
    r=catalog.resolve('alpha','database','legacy','app-a')
    b=manifest('beta',databases={'DB':{'database_id':r['id'],'migrations':'migrations'}})
    catalog.grant(r['id'],'app:beta','write')
    with pytest.raises(ValueError,match='migration'):
        catalog.validate(b,'app-b',None)


def test_shared_database_preview_graph_uses_one_isolated_database(catalog):
    shared=catalog.create('database','Shared')
    parents=[]
    for app in ('alpha','beta'):
        catalog.grant(shared['id'],'app:'+app,'write')
        m=manifest(app,databases={'DB':{'database_id':shared['id']}})
        catalog.adopt(m,'id-'+app);parents.append(m)
    a=catalog.preview(parents[0],'id-alpha','review')
    b=catalog.preview(parents[1],'id-beta','review')
    assert a.databases['DB'].database_id==b.databases['DB'].database_id!=shared['id']
    assert catalog.preview(parents[0],'id-alpha','other').databases['DB'].database_id!=a.databases['DB'].database_id


def test_discover_retained_data_does_not_duplicate_new_resource_ids(catalog,tmp_path):
    from hoshiko._resources import ResourceStore
    store=ResourceStore(tmp_path)
    try:
        bucket=catalog.create('bucket','Evidence')
        store.r2_put(bucket['storage_key'],{'key':'one'},b'one')
        store.kv_put('detached-old',{'key':'one'},b'value')
        catalog.discover(store);catalog.discover(store)
        assert len(catalog.list('bucket'))==1
        assert catalog.list('store')[0]['name']=='detached-old'
        assert catalog.list('store')[0]['bindings']==[]
    finally:store.close()


def test_historical_databases_remain_discoverable_without_active_bindings(catalog):
    import json
    rows=[('app-a',json.dumps({'name':'alpha','databases':{'OLD':{'database_id':'retained','migrations':'migrations'}}}))]
    catalog.discover_databases(rows)
    r=catalog.list('database')[0]
    assert r['storage_app']=='app-a' and r['storage_key']=='retained'
    assert r['bindings']==[] and r['migration_owner']=='alpha'
