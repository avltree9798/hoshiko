"""API contracts for the deployable Watchtower showcase; uses real Hoshiko workers."""
import json
from pathlib import Path

import pytest

from conftest import EXAMPLES,run_cli,wait_for
from hoshiko.cli import management_request


@pytest.fixture
def showcase(servers,tmp_path):
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    for project in ('watchtower-intel','watchtower'):
        result=run_cli('deploy',str(EXAMPLES/project),'--data-dir',str(data),'--no-index')
        assert result.returncode==0,result.stderr
    management_request(data,{'op':'secret_put','app':'watchtower','name':'RECEIPT_KEY','value':'test-only-signing-key'})
    management_request(data,{'op':'secret_put','app':'watchtower','name':'ACCESS_CODE','value':'test-only-access-code'})
    status,headers,_=server.json('POST','/api/session',headers={'host':'watchtower.localhost','content-type':'application/json'},body=b'{"code":"test-only-access-code"}')
    assert status==200
    cookie=headers['set-cookie'].split(';',1)[0]
    def api(method,path,payload=None):
        return server.json(method,path,headers={'host':'watchtower.localhost','content-type':'application/json','cookie':cookie},body=json.dumps(payload).encode() if payload is not None else None)
    api.cookie=cookie
    return server,data,api


def test_watchtower_api_full_incident_journey(showcase):
    server,data,api=showcase
    status,_,config=api('GET','/api/config')
    assert status==200 and config['signing_enabled']
    assert 'test-only-signing-key' not in json.dumps(config)
    assert server.json('GET','/api/state',headers={'host':'watchtower.localhost'})[0]==401
    assert server.json('POST','/api/session',headers={'host':'watchtower.localhost','content-type':'application/json'},body=b'{"code":"wrong"}')[0]==401
    assert server.json('POST','/api/session',headers={'host':'watchtower.localhost','content-type':'application/json'},body=json.dumps({'code':'\u2603'}).encode())[0]==401
    assert 'HttpOnly' in server.request('POST','/api/session',headers={'host':'watchtower.localhost','content-type':'application/json'},body=b'{"code":"test-only-access-code"}')[1]['set-cookie']
    assert server.json('POST','/api/alarm',headers={'host':'watchtower.localhost','cookie':api.cookie,'origin':'https://untrusted.example','content-type':'application/json'},body=b'{}')[0]==403
    assert server.json('GET','/api/state',headers={'host':'watchtower.localhost','cookie':api.cookie+'tampered'})[0]==401
    assert api('GET','/api/catalog')[0]==200
    assert api('GET','/api/catalog')[1]['x-cache']=='hit'
    assert api('POST','/api/incidents',{'title':'','category':'Suspicious login','summary':'book'})[0]==400
    status,_,incident=api('POST','/api/incidents',{'title':'Repeated failed sign-ins','category':'Credential abuse','summary':'Twenty failed logins followed by a successful sign-in'})
    assert status==202,incident
    id=incident['id']
    def resolved():
        result=api('GET','/api/incidents/'+id)[2]
        return result if result.get('status')=='resolved' else None
    result=wait_for(resolved,timeout=25)
    assert result['assessment']['provider']=='Watchtower Intel' and result['receipt']
    assert api('GET',f'/api/incidents/{id}/receipt')[2]['valid']
    status,headers,body=server.request('GET',f'/api/incidents/{id}/report',headers={'host':'watchtower.localhost','cookie':api.cookie})
    assert status==200 and b'Repeated failed sign-ins' in body and 'attachment' in headers['content-disposition']
    status,_,_=server.request('PUT',f'/api/incidents/{id}/attachment',headers={'host':'watchtower.localhost','cookie':api.cookie,'content-type':'application/octet-stream'},body=b'\x00\xff')
    assert status==201
    assert server.request('GET',f'/api/incidents/{id}/attachment',headers={'host':'watchtower.localhost','cookie':api.cookie})[2]==b'\x00\xff'
    state=api('GET','/api/state')[2]
    assert state['ledger']['resolved']==1 and len(state['incidents'])==1
    assert api('POST','/api/alarm',{})[0]==202
    wait_for(lambda:api('GET','/api/state')[2]['ledger']['alarms']>=1,timeout=10)
    management_request(data,{'op':'trigger_scheduled','app':'watchtower'})
    assert api('GET','/api/state')[2]['summary']['resolved']==1
    workflow=management_request(data,{'op':'workflow_manage','app':'watchtower','binding':'TRIAGE','action':'get','id':id})
    assert workflow['run']['status']=='completed' and len(workflow['steps'])>=4
    assert b'"stage"' in server.request('GET','/api/stream',headers={'host':'watchtower.localhost','cookie':api.cookie})[2]
    assert api('GET','/api/unknown')[0]==404


def test_watchtower_static_files_and_rate_limit(showcase):
    server,_,api=showcase
    status,headers,body=server.request('GET','/',headers={'host':'watchtower.localhost','cookie':api.cookie})
    assert status==200 and b'Watchtower' in body and headers['content-type'].startswith('text/html')
    assert server.request('GET','/app.js',headers={'host':'watchtower.localhost','cookie':api.cookie})[0]==200
    statuses=[api('POST','/api/limit',{})[0] for _ in range(14)]
    assert 200 in statuses and 429 in statuses
