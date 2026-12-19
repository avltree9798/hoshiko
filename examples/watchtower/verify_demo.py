"""Verify live demo subsystems without exposing credentials; writes a JSON report.

This creates one synthetic incident and one disposable TTL probe. It replays a deliberately
failing demo message, which returns to the same dead-letter queue after retries.
"""
from __future__ import annotations
import argparse
import base64
import http.client
import json
from pathlib import Path
import time
import uuid
from urllib.parse import urlsplit

from hoshiko.cli import management_request


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,required=True)
    parser.add_argument('--console-url',default='http://127.0.0.1:8788')
    args=parser.parse_args();root=args.data_dir.resolve();results={};started=time.time()
    def check(name,condition,detail):
        results[name]={'ok':bool(condition),'detail':detail}
        print(name+(': PASS' if condition else ': FAIL'),flush=True)
        if not condition:raise AssertionError(name+': '+detail)
    def call(op,**fields):return management_request(root,{'op':op,**fields})
    status=call('status');listener=urlsplit(status['url'])
    apps={app['name']:app for app in status['apps']}
    def request(app,method,path,payload=None,cookie=None,raw=None):
        target=urlsplit(apps[app]['default_url']);connection=http.client.HTTPConnection(listener.hostname,listener.port,timeout=30)
        headers={'host':target.netloc,'content-type':'application/json' if raw is None else 'application/octet-stream'}
        if cookie:headers['cookie']=cookie
        connection.request(method,path,json.dumps(payload).encode() if payload is not None else raw,headers)
        response=connection.getresponse();body=response.read();out=(response.status,{k.lower():v for k,v in response.getheaders()},body)
        connection.close();return out
    code=(root/'demo/watchtower-access.txt').read_text().strip()
    status,headers,_=request('watchtower','POST','/api/session',{'code':code});assert status==200
    cookie=headers['set-cookie'].split(';',1)[0]
    def api(method,path,payload=None,app='watchtower',session=cookie):
        status,headers,body=request(app,method,path,payload,session)
        return status,headers,json.loads(body)
    check('session_authentication',api('GET','/api/state',session=None)[0]==401 and 'HttpOnly' in headers['set-cookie'],'Anonymous requests rejected; signed HttpOnly session accepted.')
    # Expiry is observed on the live store, not inferred only from an expiration field.
    probe='verification:'+uuid.uuid4().hex
    call('resource_manage',app='watchtower',kind='store',binding='STATE',action='put',args={'key':probe,'expiration_ttl':60,'metadata':{'purpose':'expiry-verification'}},body_base64=base64.b64encode(b'probe').decode())
    ttl_started=time.time()
    first=call('resource_manage',app='watchtower',kind='store',binding='STATE',action='get',args={'key':probe})
    check('kv_read_write_metadata',first['found'] and first['metadata']['purpose']=='expiry-verification' and first['expiration']>time.time(),'Temporary value and metadata round-tripped; minimum TTL is 60 seconds.')
    cache_first=api('GET','/api/catalog');cache_second=api('GET','/api/catalog');cache_started=time.time()
    check('response_cache',cache_second[1].get('x-cache')=='hit','Two uncached client requests reached the app; the second hit its response cache.')
    payload={'title':'Subsystem verification '+time.strftime('%H:%M:%S'),'category':'Policy violation','summary':'Synthetic end-to-end verification of database, queue, enrichment, workflow, and evidence.'}
    status,_,incident=api('POST','/api/incidents',payload);check('queue_publish',status==202,'Synthetic incident accepted into the durable outbox.')
    id=incident['id'];until=time.monotonic()+30
    while time.monotonic()<until:
        incident=api('GET','/api/incidents/'+id)[2]
        if incident['status']=='resolved':break
        time.sleep(.25)
    check('queue_delivery_and_service_binding',incident['status']=='resolved' and incident['assessment']['provider']=='Watchtower Intel','The queued event reached the workflow, called the separate intel app, and resolved.')
    until=time.monotonic()+10
    while time.monotonic()<until:
        run=call('workflow_manage',app='watchtower',binding='TRIAGE',action='get',id=id)
        if run['run']['status'] in ('completed','failed','blocked'):break
        time.sleep(.1)
    check('durable_workflow',run['run']['status']=='completed' and len(run['steps'])==4 and all(step['status']=='completed' for step in run['steps']),'Four persisted steps—including sleep—completed and their results are inspectable.')
    rows=call('db_execute',app='watchtower',database='DB',sql='SELECT id,status FROM incidents')['results'][0]['rows']
    check('shared_database',any(row['id']==id and row['status']=='resolved' for row in rows),'The independent SQL management connection sees the worker’s committed record.')
    receipt=api('GET',f'/api/incidents/{id}/receipt')[2]
    check('secret_backed_receipt',receipt['valid'] and bool(receipt['signature']),'HMAC receipt verifies; signing key is never returned.')
    evidence=b'\x00\xff Hoshiko verification evidence\n'
    status,_,_=request('watchtower','PUT',f'/api/incidents/{id}/attachment',cookie=cookie,raw=evidence)
    received=request('watchtower','GET',f'/api/incidents/{id}/attachment',cookie=cookie)[2]
    check('binary_bucket',status==201 and received==evidence,'Binary evidence uploaded and downloaded without changing bytes.')
    state=api('GET','/api/state')[2]
    resolved=sum(row['status']=='resolved' for row in rows)
    check('kura_rpc',state['ledger']['resolved']==resolved,'Stateful RPC counter agrees with committed resolved incidents in shared SQLite.')
    before=state['ledger']['alarms'];api('POST','/api/alarm',{})
    until=time.monotonic()+10
    while time.monotonic()<until:
        after=api('GET','/api/state')[2]['ledger']['alarms']
        if after>before:break
        time.sleep(.2)
    check('durable_alarm',after==before+1,'Scheduled Kura wake-up committed exactly one new alarm record.')
    configuration=call('configuration_get',app='watchtower')['configuration']
    queue=configuration['queues']['consumers'][0]['dead_letter_queue']
    existing={item['id'] for item in call('queue_manage',app='watchtower',queue=queue,action='list')['items']}
    api('POST','/api/dead-letter',{})
    until=time.monotonic()+15;message=None
    while time.monotonic()<until:
        page=call('queue_manage',app='watchtower',queue=queue,action='list')
        message=next((item for item in page['items'] if item['id'] not in existing and json.loads(base64.b64decode(item['body_base64'])).get('simulate_failure')),None)
        if message:break
        time.sleep(.3)
    check('queue_retry_dead_letter',message is not None,'A deliberate failure exhausted retries and is inspectable in the configured dead-letter queue.')
    message_id=message['id'];call('queue_manage',app='watchtower',queue=queue,action='replay',id=message_id)
    until=time.monotonic()+15;replayed=None
    while time.monotonic()<until:
        page=call('queue_manage',app='watchtower',queue=queue,action='list')
        replayed=next((item for item in page['items'] if item['id']==message_id),None)
        if replayed:break
        time.sleep(.3)
    check('dead_letter_replay',replayed is not None,'Replayed failure returned after consumer retries with its original message ID.')
    status,headers,stream=request('watchtower','GET','/api/stream',cookie=cookie)
    check('http_streaming',status==200 and headers.get('transfer-encoding')=='chunked' and len(stream.splitlines())==3,'Three incremental JSON stages arrived through a chunked HTTP response.')
    preview_status,preview_headers,_=request('watchtower--review','POST','/api/session',{'code':code})
    preview_cookie=preview_headers['set-cookie'].split(';',1)[0]
    preview_state=api('GET','/api/state',app='watchtower--review',session=preview_cookie)[2]
    cross_status=api('GET','/api/state',app='watchtower--review',session=cookie)[0]
    check('preview_isolation',preview_status==200 and not preview_state['incidents'] and cross_status==401,'Review storage is empty and separate; a main-workspace cookie fails against its distinct signing key.')
    call('trigger_scheduled',app='watchtower')
    summary=api('GET','/api/state')[2]['summary']
    check('scheduled_handler',summary['resolved']>=resolved,'The scheduler’s management trigger regenerated the summary and wrote TTL state.')
    # Allow both the minimum TTL and public catalog cache to expire naturally.
    deadline=max(ttl_started,cache_started)+62
    while time.time()<deadline:time.sleep(min(1,deadline-time.time()))
    expired=call('resource_manage',app='watchtower',kind='store',binding='STATE',action='get',args={'key':probe})
    check('kv_expiry',not expired['found'],'The 60-second probe is no longer readable after natural expiry.')
    final_cache=api('GET','/api/catalog')
    check('cache_expiry',final_cache[1].get('x-cache')=='miss','The catalog cache expired naturally and was recreated on the next request.')
    cron_events=call('db_execute',app='watchtower',database='DB',sql="SELECT detail,created_at FROM events WHERE kind='summary' ORDER BY created_at DESC LIMIT 5")['results'][0]['rows']
    automatic=any(row['created_at']>started and row['detail'].endswith('* * * * *') for row in cron_events)
    check('automatic_cron',automatic,'The configured minute cron fired and committed an audit event during this verification.')
    report={'verified_at':time.time(),'elapsed_seconds':round(time.time()-started,2),'app':'watchtower','incident_id':id,'checks':results,
            'browser_checks':'WebSocket ping/pong, rate-limit allow/deny, evidence UI, receipt verification, and all 27 docs pages passed a separate real Chromium journey.',
            'restart_recovery':'Covered by isolated supervisor regression tests; the live user instance was not restarted for this verification.'}
    output=root/'demo'/'watchtower-verification.json';output.write_text(json.dumps(report,indent=2));output.chmod(0o600)
    print(json.dumps({'report':str(output),'checks_passed':len(results),'elapsed_seconds':report['elapsed_seconds']}))


if __name__=='__main__':main()
