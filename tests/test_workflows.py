import asyncio

import pytest

from hoshiko._workflows import WorkflowStore


def test_journal_sleep_retry_restart_and_idempotent_creation(tmp_path):
    path=tmp_path/'workflow.sqlite3'
    store=WorkflowStore(path)
    def call(op,**args): return asyncio.run(store.run('app:FLOW',op,args,b''))[0]
    call('create',id='order-1',params={'order':1},version=1)
    call('create',id='order-1',params={'order':1},version=1)
    with pytest.raises(ValueError):call('create',id='order-1',params={'order':2},version=1)
    run=store.claim('app:FLOW',1)
    assert run['id']=='order-1'
    call('step_complete',id='order-1',lease=run['lease'],name='charge',result={'receipt':'r1'})
    call('sleep',id='order-1',lease=run['lease'],name='wait',seconds=0)
    store.close();store=WorkflowStore(path)
    resumed=store.claim('app:FLOW',1)
    assert resumed['id']=='order-1'
    result=call('step_get',id='order-1',lease=resumed['lease'],name='charge')
    assert result['result']=={'receipt':'r1'}
    with pytest.raises(ValueError):call('step_complete',id='order-1',lease=run['lease'],name='stale',result=1)
    call('finish',id='order-1',lease=resumed['lease'],result={'done':True})
    assert call('get',id='order-1')['run']['status']=='completed'
    assert store.claim('app:FLOW',1) is None
    store.close()


def test_workflow_runs_sleep_and_resume_in_real_supervisor(servers,tmp_path):
    from conftest import run_cli,wait_for
    from hoshiko.cli import management_request
    project=tmp_path/'project';project.mkdir()
    (project/'requirements.lock').write_text('')
    (project/'hoshi.toml').write_text('name="workflow-demo"\nentrypoint="app:fetch"\n[workflows.FLOW]\nclass="app:Order"\n')
    (project/'app.py').write_text('''from hoshiko import Workflow,Response
class Order(Workflow):
    async def run(self,event,step):
        value=await step.do('double',lambda:event.params['value']*2)
        await step.sleep('pause',0.1)
        return await step.do('finish',lambda:{'value':value})
async def fetch(request,env):
    run=await env.FLOW.create('sdk-run',{'value':3})
    return Response.json({'id':run.id})
''')
    data=tmp_path/'data';s=servers(['serve','--data-dir',str(data)]).start()
    result=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index')
    assert result.returncode==0,result.stderr
    assert s.json('GET','/')[2]=={'id':'sdk-run'}
    def finished():
        result=management_request(data,{'op':'workflow_manage','app':'workflow-demo','binding':'FLOW','action':'get','id':'sdk-run'})
        return result if result['run']['status'] in ('completed','failed') else None
    run=wait_for(finished,timeout=20)
    assert run['run']['status']=='completed',run
    assert run['run']['result']=={'value':6}
    assert [step['name'] for step in run['steps']]==['double','pause','finish']


def test_retry_policy_version_review_and_cancel_are_persistent(tmp_path):
    path=tmp_path/'workflow.sqlite3';store=WorkflowStore(path)
    def call(op,**args):return asyncio.run(store.run('app:FLOW',op,args,b''))[0]
    call('create',id='retry',params={},version=1)
    run=store.claim('app:FLOW',1)
    call('step_complete',id='retry',lease=run['lease'],name='already-done',result=42)
    # Simulate supervisor death while the run is executing.
    store.close();store=WorkflowStore(path)
    run=store.claim('app:FLOW',1)
    assert run['attempt']==2
    assert call('step_get',id='retry',lease=run['lease'],name='already-done')['step']['result']==42
    call('step_failed',id='retry',lease=run['lease'],name='flaky',error='temporary',retries=1,delay=0)
    store.close();store=WorkflowStore(path)
    run=store.claim('app:FLOW',1)
    call('step_failed',id='retry',lease=run['lease'],name='flaky',error='again',retries=1,delay=0)
    assert call('get',id='retry')['run']['status']=='failed'
    call('retry',id='retry',version=2)
    assert store.claim('app:FLOW',3) is None
    assert call('get',id='retry')['run']['status']=='blocked'
    call('retry',id='retry',version=3)
    run=store.claim('app:FLOW',3)
    call('cancel',id='retry')
    with pytest.raises(ValueError,match='lease'):
        call('step_complete',id='retry',lease=run['lease'],name='late',result='no')
    assert call('get',id='retry')['run']['status']=='cancelled'
    store.close()
