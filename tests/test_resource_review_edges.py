"""Regression cases discovered during resource integration review."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from hoshiko._access import AccessDenied, AccessStore
from hoshiko._catalog import ResourceCatalog
from hoshiko._deployment_policy import validate_deployment_ownership
from hoshiko._manifest import _validate
from hoshiko._resource_api import ResourceAPI
from hoshiko._resources import ResourceStore


def manifest(name, queue):
    return _validate({'name':name,'entrypoint':'app:fetch','queues':{'consumers':[{'queue':queue}]}},source='test')


def test_consumer_ownership_canonicalizes_legacy_names_and_catalog_ids():
    conn=sqlite3.connect(':memory:',autocommit=True);catalog=ResourceCatalog(conn)
    try:
        first=manifest('alpha','legacy-jobs');catalog.adopt(first,'id-alpha')
        resource=catalog.resolve('alpha','queue','legacy-jobs','id-alpha')
        second=manifest('beta',resource['id']);catalog.grant(resource['id'],'app:beta','write')
        sup=SimpleNamespace(catalog=catalog,opts=SimpleNamespace(base_domain='localhost'),
                            apps={'alpha':SimpleNamespace(manifest=first,app_id='id-alpha')})
        with pytest.raises(ValueError,match='consumer'):
            validate_deployment_ownership(sup,second)
    finally:conn.close()


def test_queue_explorer_requires_queue_capability_not_storage(tmp_path):
    conn=sqlite3.connect(':memory:',autocommit=True);catalog=ResourceCatalog(conn);access=AccessStore(conn)
    resources=ResourceStore(tmp_path)
    try:
        catalog.adopt(manifest('alpha','jobs'),'id-alpha')
        resource=catalog.resolve('alpha','queue','jobs','id-alpha')
        access.set('user:storage-editor',{'alpha':['read','storage']})
        api=ResourceAPI(SimpleNamespace(catalog=catalog,access=access,resources=resources,queue_wakeup=asyncio.Event()))
        with pytest.raises(AccessDenied):
            asyncio.run(api.call('resource_explore',{'id':resource['id'],'action':'publish','_principal':'user:storage-editor','content_type':'text','body_base64':'d29yaw=='}))
    finally:resources.close();conn.close()


def test_bound_consumer_cannot_be_downgraded_to_read_only():
    conn=sqlite3.connect(':memory:',autocommit=True);catalog=ResourceCatalog(conn)
    try:
        catalog.adopt(manifest('alpha','jobs'),'id-alpha')
        resource=catalog.resolve('alpha','queue','jobs','id-alpha')
        with pytest.raises(ValueError):
            catalog.grant(resource['id'],'app:alpha','read')
    finally:conn.close()


def test_one_application_can_replay_multiple_origins_in_a_shared_dead_letter_queue(tmp_path):
    from hoshiko._platform import PlatformAPI
    resource=ResourceStore(tmp_path)
    try:
        m=_validate({'name':'alpha','entrypoint':'app:fetch','queues':{'consumers':[
            {'queue':'one','dead_letter_queue':'dead'},{'queue':'two','dead_letter_queue':'dead'}]}},source='test')
        sup=SimpleNamespace(resources=resource,queue_wakeup=asyncio.Event(),_require_active=lambda _:SimpleNamespace(manifest=m))
        meta,_=resource.queue_send('one',{'messages':[{'size':1,'content_type':'text'}]},b'x')
        resource.queue_settle([],{}, {meta['ids'][0]:'dead'})
        asyncio.run(PlatformAPI(sup).call('queue_manage',{'app':'alpha','action':'replay','queue':'dead','id':meta['ids'][0]}))
        assert resource.queue_depths()=={'one':1}
    finally:resource.close()
