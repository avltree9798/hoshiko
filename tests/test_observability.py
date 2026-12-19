import asyncio
import json
import time
import pytest


def test_trace_store_persists_links_and_limits_cross_app_reads(tmp_path):
    from hoshiko._observability import Observability
    store=Observability(tmp_path/'observability.sqlite3')
    root=store.start('front',1,'http','GET /checkout',request_id='a'*32)
    child=store.start('backend',2,'service','GET /assess',parent=root,request_id='a'*32)
    store.link('queue','message-1',child)
    store.finish(child,200);store.finish(root,200);store.close()
    store=Observability(tmp_path/'observability.sqlite3')
    assert store.parent('queue','message-1')['span_id']==child['span_id']
    assert len(store.trace(root['trace_id'],['front'])['spans'])==1
    assert len(store.trace(root['trace_id'],['front','backend'])['spans'])==2
    assert store.list_traces('front')['items'][0]['trace_id']==root['trace_id']
    store.close()


def test_error_groups_redact_credentials_reopen_and_keep_versions(tmp_path):
    from hoshiko._observability import Observability
    store=Observability(tmp_path/'observability.sqlite3')
    context=store.start('shop',1,'http','GET /private')
    entry={'app':'shop','request_id':context['trace_id'],'msg':'unhandled exception','error':'token=unlisted-token password=unlisted-password stored-secret-value','exc':'ValueError: stored-secret-value'}
    group=store.record_error(entry,context,['stored-secret-value'])
    assert not any(secret in json.dumps(group) for secret in ('stored-secret-value','unlisted-token','unlisted-password'))
    store.resolve('shop',group['id'],True,'operator')
    store.record_error(entry,dict(context,version=2),['stored-secret-value'])
    detail=store.error('shop',group['id'])
    assert detail['status']=='open' and detail['count']==2 and detail['versions']==[1,2]
    assert len(detail['occurrences'])==2
    with pytest.raises(ValueError):store.error('other',group['id'])
    store.close()


def test_trace_retention_removes_old_events_and_bounds_lists(tmp_path):
    from hoshiko._observability import Observability
    store=Observability(tmp_path/'observability.sqlite3')
    root=store.start('shop',1,'http','GET /');store.finish(root,200)
    store.conn.execute('UPDATE spans SET started=?',(time.time()-8*86400,));store.prune()
    assert store.list_traces('shop')['items']==[]
    with pytest.raises(ValueError):store.list_traces('shop',limit=0)
    store.close()


def test_http_traces_and_error_inbox_use_real_requests(servers,tmp_path):
    from conftest import run_cli,wait_for
    from hoshiko.cli import management_request as request,ManagementClientError
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    app=tmp_path/'app';app.mkdir();(app/'hoshi.toml').write_text('name="trace-demo"\nentrypoint="app:fetch"\n')
    (app/'requirements.lock').write_text('');(app/'app.py').write_text('''from hoshiko import Response
async def fetch(request,env):
    if request.path=='/fail':raise ValueError('password=do-not-record')
    return Response.text('ok')
''')
    assert run_cli('deploy',str(app),'--data-dir',str(data),'--no-index').returncode==0
    status,headers,_=server.json('GET','/fail')
    assert status==500
    def call(feature,**fields):return request(data,dict(op='developer_manage',app='trace-demo',feature=feature,**fields))
    traces=call('traces')['items'];assert traces
    trace=call('traces',action='get',id=traces[0]['trace_id']);assert any(span['name']=='GET /fail' for span in trace['spans'])
    groups=wait_for(lambda:call('errors')['items'] or None)
    assert 'do-not-record' not in json.dumps(groups)
    group=call('errors',action='get',id=groups[0]['id']);assert group['occurrences']
    call('errors',action='resolve',id=group['id'])
    request(data,dict(op='access_manage',action='set',principal='user:reader',policy={'trace-demo':['read']}))
    with pytest.raises(ManagementClientError,match='permission denied'):call('errors',action='resolve',id=group['id'],_principal='user:reader')


def test_service_queue_and_workflow_remain_linked_to_ingress_request(servers,tmp_path):
    from conftest import run_cli,wait_for
    from hoshiko.cli import management_request as request
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    backend=tmp_path/'backend';backend.mkdir();(backend/'hoshi.toml').write_text('name="trace-backend"\nentrypoint="app:fetch"\n')
    (backend/'requirements.lock').write_text('');(backend/'app.py').write_text('from hoshiko import Response\nasync def fetch(request,env):return Response.text("linked")\n')
    app=tmp_path/'front';app.mkdir();(app/'hoshi.toml').write_text('''name="trace-front"
entrypoint="app:fetch"
[[links]]
binding="BACKEND"
hoshi="trace-backend"
[[queues.producers]]
binding="JOBS"
queue="trace-jobs"
[[queues.consumers]]
queue="trace-jobs"
max_batch_size=1
max_batch_timeout=0.01
[workflows.FLOW]
class="app:Flow"
''')
    (app/'requirements.lock').write_text('');(app/'app.py').write_text('''from hoshiko import Response,Request,Workflow
class Flow(Workflow):
    async def run(self,event,step):return await step.do('complete',lambda: {'ok':True})
async def queue(batch,env):
    for message in batch:
        await env.FLOW.create(message.id,{})
        message.ack()
async def fetch(request,env):
    await env.BACKEND.fetch(Request('http://backend/health'))
    await env.JOBS.send({'work':True})
    return Response.json({'ok':True})
''')
    for project in (backend,app):
        result=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index');assert result.returncode==0,result.stderr
    status,headers,_=server.json('GET','/start',headers={'host':'trace-front.localhost'})
    assert status==200
    trace_id=next(value for key,value in headers.items() if key.lower()=='hoshiko-trace-id')
    def read():return request(data,dict(op='developer_manage',app='trace-front',feature='traces',action='get',id=trace_id))
    def linked():
        value=read()
        return value if {'http','service','queue','workflow'}<={span['kind'] for span in value['spans']} else None
    trace=wait_for(linked,timeout=15)
    assert any(span['app']=='trace-backend' for span in trace['spans'])
    assert any(span['kind']=='workflow' and span['ended_at'] for span in trace['spans'])


def test_batch_trace_links_are_visible_from_each_origin(tmp_path):
    from hoshiko._observability import Observability
    store=Observability(tmp_path/'observability.sqlite3')
    first=store.start('shop',1,'http','GET /one');second=store.start('shop',1,'http','GET /two')
    batch=store.start('shop',1,'queue','orders',parent=first,links=[first,second])
    store.finish(first,200);store.finish(second,200);store.finish(batch,'ok')
    trace=store.trace(second['trace_id'],['shop'])
    assert any(span['span_id']==batch['span_id'] for span in trace['spans'])
    store.close()
