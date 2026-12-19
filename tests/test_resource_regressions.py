"""Desired ownership invariants, replacing architectural defect characterizations."""
import asyncio
from types import SimpleNamespace

import pytest

from conftest import run_cli
from hoshiko._manifest import _validate
from hoshiko._platform import PlatformAPI
from hoshiko._previews import preview_manifest
from hoshiko._resources import ResourceStore
from hoshiko._workflows import WorkflowStore


def project_at(tmp_path, name, extra=''):
    project = tmp_path / name
    project.mkdir()
    (project / 'requirements.lock').write_text('')
    (project / 'app.py').write_text('from hoshiko import Response\nasync def fetch(request,env):return Response.text("ok")\nasync def queue(batch,env):pass\n')
    (project / 'hoshi.toml').write_text(f'name="{name}"\nentrypoint="app:fetch"\n' + extra)
    return project


@pytest.mark.parametrize('claimed_route', ['beta.localhost', 'private.test', '*.localhost'])
def test_application_cannot_claim_another_app_route(servers, tmp_path, claimed_route):
    data = tmp_path / 'data'
    servers(['serve', '--data-dir', str(data)]).start()
    beta = project_at(tmp_path, 'beta', 'routes=["private.test"]\n')
    result = run_cli('deploy', str(beta), '--data-dir', str(data), '--no-index')
    assert result.returncode == 0, result.stderr
    alpha = project_at(tmp_path, 'alpha', f'routes=["{claimed_route}"]\n')
    result = run_cli('deploy', str(alpha), '--data-dir', str(data), '--no-index')
    assert result.returncode != 0, 'Conflicting host ownership was accepted'


def test_queue_has_one_registered_consumer_application(servers, tmp_path):
    data = tmp_path / 'data'
    servers(['serve', '--data-dir', str(data)]).start()
    consumer = '[[queues.consumers]]\nqueue="jobs"\nmax_batch_timeout=0\n'
    for name in ('alpha', 'beta'):
        project = project_at(tmp_path, name, consumer)
        result = run_cli('deploy', str(project), '--data-dir', str(data), '--no-index')
        if name == 'alpha':
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0, 'A second competing consumer was accepted'


def test_shared_dead_letter_queue_replay_checks_recorded_origin(tmp_path):
    resources = ResourceStore(tmp_path)
    def manifest(name, queue):
        return _validate({'name': name, 'entrypoint': 'app:fetch', 'queues': {'consumers': [
            {'queue': queue, 'dead_letter_queue': 'common-dead'}]}}, source='test')
    apps = {name: SimpleNamespace(manifest=manifest(name, queue)) for name, queue in
            [('alpha', 'queue-a'), ('beta', 'queue-b')]}
    api = PlatformAPI(SimpleNamespace(resources=resources, queue_wakeup=asyncio.Event(), _require_active=apps.__getitem__))
    try:
        meta, _ = resources.queue_send('queue-b', {'messages': [{'size': 4, 'content_type': 'text'}]}, b'data')
        message_id = meta['ids'][0]
        resources.queue_settle([], {}, {message_id: 'common-dead'})
        request = {'queue': 'common-dead', 'action': 'replay', 'id': message_id}
        with pytest.raises(ValueError):
            asyncio.run(api.call('queue_manage', {'app': 'alpha', **request}))
        assert resources.conn.execute('SELECT queue FROM queue WHERE id=?', (message_id,)).fetchone()[0] == 'common-dead'
        asyncio.run(api.call('queue_manage', {'app': 'beta', **request}))
        assert resources.conn.execute('SELECT queue FROM queue WHERE id=?', (message_id,)).fetchone()[0] == 'queue-b'
    finally:
        resources.close()


def test_review_environment_preserves_shared_resource_graph():
    def manifest(name):
        return _validate({'name': name, 'entrypoint': 'app:fetch',
            'buckets': [{'binding': 'FILES', 'bucket': 'shared-files'}],
            'stores': [{'binding': 'KV', 'id': 'shared-store'}],
            'queues': {'producers': [{'binding': 'JOBS', 'queue': 'shared-jobs'}]}}, source='test')
    alpha, beta = manifest('alpha'), manifest('beta')
    a, b = preview_manifest(alpha, 'review'), preview_manifest(beta, 'review')
    assert a.r2_buckets['FILES'] == b.r2_buckets['FILES'] != alpha.r2_buckets['FILES']
    assert a.kv_namespaces['KV'] == b.kv_namespaces['KV'] != alpha.kv_namespaces['KV']
    assert a.queue_producers['JOBS'] == b.queue_producers['JOBS'] != alpha.queue_producers['JOBS']
    assert preview_manifest(alpha, 'other').r2_buckets['FILES'] != a.r2_buckets['FILES']


def test_workflow_binding_rename_keeps_durable_runs(tmp_path):
    store = WorkflowStore(tmp_path / 'workflows.sqlite3')
    def manifest(alias):
        return _validate({'name': 'alpha', 'entrypoint': 'app:fetch',
                          'workflows': {alias: {'class': 'app:Order'}}}, source='test')
    dep = SimpleNamespace(manifest=manifest('OLD'), app_id='alpha-id', version=1)
    api = PlatformAPI(SimpleNamespace(workflow_store=store, _require_active=lambda name: dep))
    try:
        asyncio.run(api.call('workflow_manage', {'app': 'alpha', 'binding': 'OLD',
                    'action': 'create', 'id': 'pending-order', 'params': {'order': 1}}))
        dep.manifest = manifest('NEW')
        result = asyncio.run(api.call('workflow_manage', {'app': 'alpha', 'binding': 'NEW', 'action': 'get', 'id': 'pending-order'}))
        assert result['run']['params'] == {'order': 1}
        assert result['run']['status'] == 'pending'
    finally:
        store.close()


def test_legacy_dead_letter_without_provenance_is_not_guessed(tmp_path):
    resources = ResourceStore(tmp_path)
    manifest = _validate({'name': 'alpha', 'entrypoint': 'app:fetch', 'queues': {'consumers': [
        {'queue': 'queue-a', 'dead_letter_queue': 'common-dead'}]}}, source='test')
    dep = SimpleNamespace(manifest=manifest)
    api = PlatformAPI(SimpleNamespace(resources=resources, queue_wakeup=asyncio.Event(), _require_active=lambda name: dep))
    try:
        meta, _ = resources.queue_send('common-dead', {'messages': [{'size': 1, 'content_type': 'text'}]}, b'x')
        with pytest.raises(ValueError, match='origin'):
            asyncio.run(api.call('queue_manage', {'app': 'alpha', 'queue': 'common-dead', 'action': 'replay', 'id': meta['ids'][0]}))
    finally:
        resources.close()


def test_workflow_legacy_journal_adoption_survives_restart_and_alias_change(tmp_path):
    path = tmp_path / 'journal.sqlite3'
    store = WorkflowStore(path)
    store.operate('app-id:OLD', 'create', {'id': 'legacy', 'params': {'value': 7}, 'version': 1})
    namespace = store.namespace('app-id', 'OLD', {'class': 'app:Order'})
    store.close()
    store = WorkflowStore(path)
    try:
        assert store.namespace('app-id', 'NEW', {'class': 'app:Order'}) == namespace
        assert store.operate(namespace, 'get', {'id': 'legacy'})[0]['run']['params'] == {'value': 7}
        assert store.namespace('other-app', 'NEW', {'class': 'app:Order'}) != namespace
    finally:
        store.close()


def test_preview_service_links_follow_environment_graph():
    manifest = _validate({'name': 'alpha', 'entrypoint': 'app:fetch',
                         'services': [{'binding': 'BACKEND', 'service': 'beta'}]}, source='test')
    preview = preview_manifest(manifest, 'review')
    assert preview.services['BACKEND'] == 'beta--review'


def test_explicit_workflow_identity_survives_class_and_binding_renames(tmp_path):
    old=_validate({'name':'alpha','entrypoint':'app:fetch','workflows':{'OLD':{'class':'app:Old','id':'order-processing'}}},source='test')
    new=_validate({'name':'alpha','entrypoint':'app:fetch','workflows':{'NEW':{'class':'app:New','id':'order-processing'}}},source='test')
    store=WorkflowStore(tmp_path/'journal.sqlite3')
    try:
        ns=store.namespace('app-id','OLD',old.workflows['OLD'])
        store.operate(ns,'create',{'id':'one','params':{},'version':1})
        assert store.namespace('app-id','NEW',new.workflows['NEW'])==ns
    finally:store.close()


def test_catch_all_route_remains_a_fallback_without_stealing_claims():
    from hoshiko._deployment_policy import validate_deployment_ownership
    gateway=_validate({'name':'gateway','entrypoint':'app:fetch','routes':['*']},source='test')
    notes=_validate({'name':'notes','entrypoint':'app:fetch','routes':['notes.test']},source='test')
    sup=SimpleNamespace(opts=SimpleNamespace(base_domain='localhost'),apps={'gateway':SimpleNamespace(manifest=gateway)})
    validate_deployment_ownership(sup,notes)
    sup.apps['notes']=SimpleNamespace(manifest=notes)
    second=_validate({'name':'other','entrypoint':'app:fetch','routes':['*']},source='test')
    with pytest.raises(ValueError):validate_deployment_ownership(sup,second)


def test_changing_an_explicit_workflow_id_creates_a_separate_journal(tmp_path):
    store=WorkflowStore(tmp_path/'journal.sqlite3')
    try:
        old=store.namespace('app-id','ORDERS',{'class':'app:Order','id':'orders-v1'})
        store.operate(old,'create',{'id':'one','params':{},'version':1})
        new=store.namespace('app-id','ORDERS',{'class':'app:Order','id':'orders-v2'})
        assert new!=old
        assert store.operate(new,'list',{})[0]['items']==[]
        assert store.operate(old,'get',{'id':'one'})[0]['run']['params']=={}
    finally:store.close()


def test_explicit_workflow_ids_cannot_collide_with_python_class_targets(tmp_path):
    store=WorkflowStore(tmp_path/'journal.sqlite3')
    try:
        a=store.namespace('app-id','DEFAULT',{'class':'id:Order'})
        b=store.namespace('app-id','EXPLICIT',{'class':'app:Order','id':'Order'})
        assert a!=b
    finally:store.close()
