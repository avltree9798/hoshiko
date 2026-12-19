"""Historical pre-remediation characterization probes (not default regression tests).

Current acceptance tests are test_resource_regressions.py and test_catalog.py.
The defect assertions below intentionally describe the audited older worktree.

Run: python -m pytest tests/resource_model_audit.py -q -s
Assertions document today's behavior, including undesirable behavior identified in the audit.
All data, identities, applications, and supervisors are disposable test fixtures.
"""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from conftest import run_cli,wait_for
from hoshiko.cli import management_request,ManagementClientError
from hoshiko._manifest import _validate
from hoshiko._platform import PlatformAPI
from hoshiko._previews import preview_manifest
from hoshiko._resources import ResourceStore
from hoshiko._workflows import WorkflowStore

APP='''from hoshiko import Response
async def fetch(request,env):
    if request.path=='/db':
        if request.method=='PUT':
            await env.DB.prepare("INSERT OR REPLACE INTO entries VALUES('key',?)").bind(request.text()).run()
        return Response.json(await env.DB.prepare("SELECT value FROM entries WHERE key='key'").first())
    if request.path=='/store':
        if request.method=='PUT':await env.STORE.put('key',request.body)
        return Response.json({'value':await env.STORE.get('key')})
    if request.path=='/bucket':
        if request.method=='PUT':await env.BUCKET.put('key',request.body)
        obj=await env.BUCKET.get('key')
        return Response.json({'value':obj.text() if obj else None})
    if request.path=='/consumed':
        return Response.json((await env.DB.prepare('SELECT id FROM consumed').all()).results)
    return Response.text('missing',status=404)
async def queue(batch,env):
    for message in batch:
        await env.DB.prepare('INSERT OR IGNORE INTO consumed VALUES(?)').bind(message.id).run()
        message.ack()
'''


def test_current_cross_hoshi_identity_and_rebinding_behavior(servers,tmp_path):
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    for name in ('audit-alpha','audit-beta'):
        project=tmp_path/name;project.mkdir();(project/'migrations').mkdir()
        (project/'app.py').write_text(APP);(project/'requirements.lock').write_text('')
        (project/'migrations'/'0001_tables.sql').write_text('CREATE TABLE entries(key TEXT PRIMARY KEY,value TEXT);CREATE TABLE consumed(id TEXT PRIMARY KEY);')
        text=f'''name="{name}"
entrypoint="app:fetch"
[databases.DB]
database_id="same-database-id"
migrations="migrations"
[[stores]]
binding="STORE"
id="same-store-id"
[[buckets]]
binding="BUCKET"
bucket="same-bucket-name"
[[queues.producers]]
binding="JOBS"
queue="same-queue-name"
[[queues.consumers]]
queue="same-queue-name"
max_batch_timeout=0
'''
        if name=='audit-beta':text+='[[buckets]]\nbinding="PRIVATE"\nbucket="audit-private-beta"\n'
        (project/'hoshi.toml').write_text(text)
        result=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index');assert result.returncode==0,result.stderr
    def call(op,**fields):return management_request(data,{'op':op,**fields})
    def api(app,method,path,body=None):return server.json(method,path,headers={'host':app+'.localhost'},body=body)[2]
    assert api('audit-alpha','PUT','/db',b'alpha')=={'value':'alpha'}
    assert api('audit-beta','GET','/db') is None
    api('audit-beta','PUT','/db',b'beta')
    assert api('audit-alpha','GET','/db')=={'value':'alpha'}
    api('audit-alpha','PUT','/store',b'from-alpha')
    assert api('audit-beta','GET','/store')=={'value':'from-alpha'}
    api('audit-alpha','PUT','/bucket',b'from-alpha')
    assert api('audit-beta','GET','/bucket')=={'value':'from-alpha'}
    status=call('status')
    assert sum('same-queue-name' in app['queues'] for app in status['apps'])==2
    call('queue_manage',app='audit-alpha',queue='same-queue-name',action='publish',content_type='text',body_base64=base64.b64encode(b'one job').decode())
    def settled():
        counts={app:len(api(app,'GET','/consumed')) for app in ('audit-alpha','audit-beta')}
        return counts if sum(counts.values())==1 else None
    consumer=wait_for(settled)
    # App-only grants do not authorize resource attachment, but a settings edit can select another bucket.
    call('resource_manage',app='audit-beta',kind='bucket',binding='PRIVATE',action='put',args={'key':'private-record'},body_base64=base64.b64encode(b'beta-only-data').decode())
    principal='user:audit-editor'
    call('access_manage',action='set',principal=principal,policy={'audit-alpha':['read','settings','storage']})
    with pytest.raises(ManagementClientError,match='permission denied'):
        call('resource_manage',_principal=principal,app='audit-beta',kind='bucket',binding='PRIVATE',action='get',args={'key':'private-record'})
    snapshot=call('configuration_get',_principal=principal,app='audit-alpha')
    snapshot['configuration']['r2_buckets'][0]['bucket_name']='audit-private-beta'
    snapshot['configuration']['routes']=['audit-beta.localhost']
    created=call('configuration_deploy',_principal=principal,app='audit-alpha',version=snapshot['version'],configuration=snapshot['configuration'])
    def finished():
        job=call('job_poll',_principal=principal,id=created['job'])
        return job if job['done'] else None
    assert wait_for(finished,timeout=60)['ok']
    assert api('audit-beta','GET','/db')=={'value':'alpha'}
    record=call('resource_manage',_principal=principal,app='audit-alpha',kind='bucket',binding='BUCKET',action='get',args={'key':'private-record'})
    assert base64.b64decode(record['body_base64'])==b'beta-only-data'
    call('resource_manage',_principal=principal,app='audit-alpha',kind='bucket',binding='BUCKET',action='delete',args={'key':'private-record'})
    assert call('resource_manage',app='audit-beta',kind='bucket',binding='PRIVATE',action='get',args={'key':'private-record'})['object'] is None
    print(json.dumps({'database_same_id':'isolated per hoshi','bucket_same_name':'shared','store_same_id':'shared','duplicate_queue_consumer_deploy':'accepted','observed_queue_consumer':consumer,'app_only_editor_rebound_and_deleted_beta_bucket_data':True,'app_only_editor_claimed_beta_default_hostname':True}))


def test_dead_letter_replay_loses_original_source_queue(tmp_path):
    resources=ResourceStore(tmp_path)
    def manifest(name,queue):return _validate({'name':name,'entrypoint':'app:fetch','queues':{'consumers':[{'queue':queue,'dead_letter_queue':'common-dead'}]}},source='audit')
    apps={name:SimpleNamespace(manifest=manifest(name,queue)) for name,queue in [('audit-alpha','queue-a'),('audit-beta','queue-b')]}
    sup=SimpleNamespace(resources=resources,queue_wakeup=asyncio.Event(),_require_active=apps.__getitem__)
    api=PlatformAPI(sup)
    try:
        meta,_=resources.queue_send('queue-b',{'messages':[{'size':4,'content_type':'text','delay_seconds':0}]},b'data')
        id=meta['ids'][0];resources.queue_settle([],{}, {id:'common-dead'})
        asyncio.run(api.call('queue_manage',{'app':'audit-alpha','queue':'common-dead','action':'replay','id':id}))
        assert resources.conn.execute('SELECT queue FROM queue WHERE id=?',(id,)).fetchone()[0]=='queue-a'
        print(json.dumps({'original_queue':'queue-b','replayed_via_alpha':'queue-a','message_id_preserved':True}))
    finally:resources.close()


def test_per_app_previews_break_an_intentionally_shared_resource_edge():
    def manifest(name):return _validate({'name':name,'entrypoint':'app:fetch','buckets':[{'binding':'FILES','bucket':'shared-files'}],'stores':[{'binding':'KV','id':'shared-store'}]},source='audit')
    a,b=manifest('audit-alpha'),manifest('audit-beta')
    assert a.r2_buckets['FILES']==b.r2_buckets['FILES']
    preview_a,preview_b=preview_manifest(a,'review'),preview_manifest(b,'review')
    assert preview_a.r2_buckets['FILES']!=preview_b.r2_buckets['FILES']
    assert preview_a.kv_namespaces['KV']!=preview_b.kv_namespaces['KV']
    print(json.dumps({'production_shared_resource':True,'two_review_previews_share_same_resource':False}))


def test_workflow_binding_alias_is_part_of_durable_identity(tmp_path):
    store=WorkflowStore(tmp_path/'workflows.sqlite3')
    try:
        store.operate('app-id:OLD_BINDING','create',{'id':'pending-run','params':{},'version':1})
        assert store.operate('app-id:NEW_BINDING','list',{})[0]['items']==[]
        assert store.operate('app-id:OLD_BINDING','list',{})[0]['items'][0]['status']=='pending'
        print(json.dumps({'workflow_alias_rename':'pending run remains in old namespace and is absent from new binding'}))
    finally:store.close()
