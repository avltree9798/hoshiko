"""Watchtower: an end-to-end demonstration of Hoshiko's application APIs.

The public demo intentionally allows local visitors to create test incidents. It never receives
management-socket access, console cookies, or an administrator token.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
from http.cookies import SimpleCookie
from urllib.parse import urlsplit
import time
import uuid
from urllib.parse import quote as urlquote

from hoshiko import Kura, Request, Response, ScheduledEvent, Workflow, rpc, websocket

log = logging.getLogger('watchtower')
CATEGORIES = ['Credential abuse', 'Suspicious login', 'Exposed secret', 'Unusual traffic', 'Policy violation']


def json_response(data, *, status=200, headers=None):
    safe={'cache-control':'no-store','x-content-type-options':'nosniff'}
    safe.update(headers or {})
    return Response.json(data,status=status,headers=safe)


def signing_key(env):
    key = getattr(env, 'RECEIPT_KEY', None)
    if not key:
        raise ValueError('Configure the RECEIPT_KEY secret before submitting an incident.')
    return key.encode()


def authenticated(request, env):
    try:
        cookie=SimpleCookie();cookie.load(request.headers.get('cookie',''))
        value=cookie['watchtower_session'].value
        expiry,nonce,mac=value.split('.')
        if not time.time()<int(expiry)<=time.time()+14401:return False
        expected=hmac.new(signing_key(env),f'session|{expiry}.{nonce}'.encode(),hashlib.sha256).hexdigest()
        return hmac.compare_digest(mac.encode(),expected.encode())
    except (KeyError,ValueError):return False


def signature(env, incident):
    message=json.dumps({key:incident[key] for key in ('id','title','category','summary')},sort_keys=True,separators=(',',':'))
    return hmac.new(signing_key(env),message.encode(),hashlib.sha256).hexdigest()


async def record(env, kind, detail, incident_id=None):
    await env.DB.prepare('INSERT INTO events(incident_id,kind,detail,created_at) VALUES(?,?,?,?)').bind(incident_id,kind,detail,time.time()).run()
    log.info('watchtower event: %s (%s)',kind,incident_id or 'ledger')


async def incident_get(env, id):
    row=await env.DB.prepare('SELECT * FROM incidents WHERE id=?').bind(id).first()
    if row is None:return None
    result=dict(row)
    result['assessment']=json.loads(result['assessment']) if result['assessment'] else None
    return result


async def fetch(request, env):
    path=request.path
    origin=request.headers.get('origin')
    target=urlsplit(request.url)
    if origin and origin != f'{target.scheme}://{target.netloc}':
        return json_response({'error':'Cross-origin requests are not allowed.'},status=403)
    if path=='/live' and request.headers.get('upgrade','').lower()=='websocket':
        if not authenticated(request,env):return json_response({'error':'Sign in first.'},status=401)
        return websocket(live)
    if not path.startswith('/api/'):
        return Response.text('Not found',status=404)
    try:
        if path=='/api/session' and request.method=='POST':
            limiter=await env.LIMITER.limit(key='login')
            if not limiter.success:return json_response({'error':'Too many attempts. Wait a minute.'},status=429)
            data=request.json();code=data.get('code') if isinstance(data,dict) else None
            expected=getattr(env,'ACCESS_CODE',None)
            if not isinstance(code,str) or not expected or not hmac.compare_digest(code.encode(),expected.encode()):
                return json_response({'error':'Enter the access code for this security lab.'},status=401)
            expiry=str(int(time.time())+14400);nonce=secrets.token_hex(16)
            mac=hmac.new(signing_key(env),f'session|{expiry}.{nonce}'.encode(),hashlib.sha256).hexdigest()
            secure='; Secure' if target.scheme=='https' else ''
            return json_response({'authenticated':True},headers={'set-cookie':f'watchtower_session={expiry}.{nonce}.{mac}; HttpOnly; SameSite=Strict; Path=/; Max-Age=14400{secure}','cache-control':'no-store'})
        if not authenticated(request,env):return json_response({'error':'Sign in to Watchtower.'},status=401)
        if path=='/api/logout' and request.method=='POST':
            return json_response({'signed_out':True},headers={'set-cookie':'watchtower_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
        if path=='/api/config' and request.method=='GET':
            return json_response({'brand':env.BRAND,'region':env.REGION,'signing_enabled':bool(getattr(env,'RECEIPT_KEY',None)),
                                  'intel_enabled':hasattr(env,'INTEL'),'console_url':getattr(env,'CONSOLE_URL','http://127.0.0.1:8788'),'docs_url':getattr(env,'DOCS_URL','http://127.0.0.1:8788/docs/'),'preview_url':getattr(env,'PREVIEW_URL',None)})
        if path=='/api/catalog' and request.method=='GET':
            key=Request('http://watchtower/catalog')
            cached=await env.caches.default.match(key)
            if cached:
                cached.headers.set('x-cache','hit')
                return cached
            response=json_response({'categories':CATEGORIES,'service':'Local incident enrichment','mode':'simulation'},headers={'cache-control':'public,max-age=60','x-cache':'miss'})
            await env.caches.default.put(key,response)
            return response
        if path=='/api/state' and request.method=='GET':
            incidents=(await env.DB.prepare('SELECT * FROM incidents ORDER BY created_at DESC LIMIT 30').all()).results
            events=(await env.DB.prepare('SELECT * FROM events ORDER BY id DESC LIMIT 16').all()).results
            return json_response({'incidents':[dict(row) for row in incidents],'events':[dict(row) for row in events],
                                  'ledger':await env.LEDGER.get_by_name('main').snapshot(),
                                  'summary':await env.STATE.get('summary',type='json')})
        if path=='/api/incidents' and request.method=='POST':
            signing_key(env)
            data=request.json()
            if not isinstance(data,dict):raise ValueError('Enter an alert title, category, and description.')
            for key in ('title','summary'):
                if not isinstance(data.get(key),str) or not 1<=len(data[key].strip())<=120:raise ValueError(f'{key.capitalize()} must be 1–120 characters.')
            if data.get('category') not in CATEGORIES:raise ValueError('Choose a supported alert category.')
            if not hasattr(env,'INTEL'):raise ValueError('Configure an isolated intel service link for this preview.')
            limited=await env.LIMITER.limit(key='incident-create')
            if not limited.success:return json_response({'error':'The triage desk is busy. Try again in a minute.'},status=429)
            id=uuid.uuid4().hex[:12]
            incident={key:data[key].strip() for key in ('title','category','summary')}
            incident.update(id=id,status='queued',created_at=time.time())
            report=f"WATCHTOWER / INCIDENT REPORT\nIncident: {id}\nTitle: {incident['title']}\nCategory: {incident['category']}\nSummary: {incident['summary']}\n"
            await env.EVIDENCE.put(f'reports/{id}.txt',report,http_metadata={'content_type':'text/plain; charset=utf-8'},custom_metadata={'incident_id':id})
            await env.DB.prepare('INSERT INTO incidents(id,title,category,summary,status,created_at) VALUES(?,?,?,?,?,?)').bind(id,incident['title'],incident['category'],incident['summary'],'queued',incident['created_at']).run()
            await env.STATE.put(f'incident:{id}',json.dumps(incident),expiration_ttl=3600,metadata={'status':'queued'})
            await record(env,'queued','Alert accepted into the triage queue',id)
            await env.OUTBOX.send({'id':id})

            return json_response(incident,status=202)
        match=re.fullmatch(r'/api/incidents/([a-f0-9]{12})(?:/(report|receipt|attachment|workflow|snapshot))?',path)
        if match:
            id,action=match.groups();incident=await incident_get(env,id)
            if incident is None:return json_response({'error':'Incident not found'},status=404)
            if not action and request.method=='GET':return json_response(incident)
            if action=='snapshot' and request.method=='GET':
                return json_response(await env.STATE.get_with_metadata(f'incident:{id}',type='json'))
            if action=='receipt' and request.method=='GET':
                return json_response({'id':id,'valid':bool(incident['receipt']) and hmac.compare_digest(incident['receipt'],signature(env,incident)),'signature':incident['receipt']})
            if action=='workflow' and request.method=='GET':
                try:return json_response(await env.TRIAGE.get(id).status())
                except Exception:return json_response({'id':id,'status':'queued'})
            if action in ('report','attachment'):
                key=f'reports/{id}.txt' if action=='report' else f'attachments/{id}'
                if action=='attachment' and request.method=='PUT':
                    if len(request.body)>256*1024:raise ValueError('Attachments are limited to 256 KiB.')
                    await env.EVIDENCE.put(key,request.body,http_metadata={'content_type':'application/octet-stream'},custom_metadata={'incident_id':id})
                    await record(env,'attachment','Attachment stored in the bucket',id)
                    return json_response({'stored':True,'size':len(request.body)},status=201)
                if request.method=='GET':
                    obj=await env.EVIDENCE.get(key)
                    if obj is None:return json_response({'error':'No attachment yet'},status=404)
                    return Response(obj.bytes(),headers={'content-type':'text/plain; charset=utf-8' if action=='report' else 'application/octet-stream',
                                                        'content-disposition':f'attachment; filename="watchtower-{id}.{ "txt" if action=="report" else "bin"}"','etag':obj.http_etag,'x-content-type-options':'nosniff','cache-control':'no-store'})
        if path=='/api/dead-letter' and request.method=='POST':
            limited=await env.LIMITER.limit(key='dead-letter-probe')
            if not limited.success:return json_response({'error':'Wait a minute before sending another failure test.'},status=429)
            await env.OUTBOX.send({'simulate_failure':True})
            await record(env,'retry_test','A synthetic failing message was sent to the outbox')
            return json_response({'queued':True},status=202)
        if path=='/api/alarm' and request.method=='POST':
            result=await env.LEDGER.get_by_name('main').arm()
            await record(env,'alarm','A durable wake-up was scheduled')
            return json_response(result,status=202)
        if path=='/api/limit' and request.method=='POST':
            result=await env.LIMITER.limit(key='demo-probe')
            return json_response({'allowed':result.success,'limit':12,'period':60},status=200 if result.success else 429)
        if path=='/api/summary' and request.method=='POST':
            await scheduled(ScheduledEvent('manual',time.time()*1000),env)
            return json_response({'generated':True})
        if path=='/api/stream' and request.method=='GET':
            async def chunks():
                for stage in ('connected','processing','complete'):
                    yield json.dumps({'stage':stage,'time':time.time()})+'\n'
                    await asyncio.sleep(0.15)
            return Response.stream(chunks(),headers={'content-type':'application/x-ndjson','cache-control':'no-store'})
        return json_response({'error':'API route not found'},status=404)
    except (ValueError,UnicodeDecodeError) as exc:
        return json_response({'error':str(exc)},status=400)


async def queue(batch, env):
    for message in batch:
        # Deliberately failed test messages are visible in the dashboard dead-letter queue.
        if message.body.get('simulate_failure'):
            message.retry()
            continue
        await env.TRIAGE.create(message.body['id'],{'id':message.body['id']})
        message.ack()


async def scheduled(event, env, ctx=None):
    row=await env.DB.prepare("SELECT count(*) AS total, sum(CASE WHEN status='resolved' THEN 1 ELSE 0 END) AS resolved FROM incidents").first()
    summary={'total':row['total'],'resolved':row['resolved'] or 0,'generated_at':time.time(),'trigger':event.cron}
    await env.STATE.put('summary',json.dumps(summary),expiration_ttl=3600,metadata={'source':'scheduled'})
    audit=record(env,'summary','Incident summary refreshed by '+event.cron)
    if ctx is not None:ctx.wait_until(audit)
    else:await audit


async def live(ws):
    await ws.send(json.dumps({'type':'connected','transport':'websocket'}))
    async for message in ws:
        if isinstance(message,str):
            await ws.send(json.dumps({'type':'pong','echo':message[:120],'time':time.time()}))


class IncidentLedger(Kura):
    def schema(self):
        self.ctx.sql.execute('CREATE TABLE IF NOT EXISTS resolved (id TEXT PRIMARY KEY)')
        self.ctx.sql.execute('CREATE TABLE IF NOT EXISTS wakeups (at REAL)')
    @rpc
    def resolved(self, id):
        self.schema()
        self.ctx.sql.execute('INSERT OR IGNORE INTO resolved VALUES(?)',(id,))
        return self.snapshot()
    @rpc
    def snapshot(self):
        self.schema()
        return {'resolved':self.ctx.sql.execute('SELECT count(*) FROM resolved').fetchone()[0],
                'alarms':self.ctx.sql.execute('SELECT count(*) FROM wakeups').fetchone()[0],
                'next_alarm':self.ctx.storage.get_alarm()}
    @rpc
    def arm(self):
        self.schema()
        self.ctx.storage.set_alarm(int(time.time()*1000)+1000)
        return self.snapshot()
    def alarm(self, info):
        self.schema()
        self.ctx.sql.execute('INSERT INTO wakeups VALUES(?)',(time.time(),))


class Triage(Workflow):
    async def run(self, event, step):
        id=event.params['id']
        async def get_assessment():
            incident=await incident_get(self.env,id)
            response=await self.env.INTEL.fetch(Request('http://intel/assess?category='+urlquote(incident['category'])))
            if response.status!=200:raise ValueError('The enrichment service could not assess this incident.')
            return response.json_body()
        assessment=await step.do('enrich-alert',get_assessment)
        async def prepare():
            await self.env.DB.prepare("UPDATE incidents SET status='investigating',assessment=? WHERE id=?").bind(json.dumps(assessment),id).run()
            await record(self.env,'investigating','Incident enriched by the local intel service',id)
            return {'id':id}
        await step.do('triage-incident',prepare)
        await step.sleep('review-window',2)
        async def deliver():
            incident=await incident_get(self.env,id)
            receipt=signature(self.env,incident)
            await self.env.DB.prepare("UPDATE incidents SET status='resolved',resolved_at=?,receipt=? WHERE id=?").bind(time.time(),receipt,id).run()
            await self.env.LEDGER.get_by_name('main').resolved(id)
            await self.env.STATE.put(f'incident:{id}',json.dumps({'id':id,'status':'resolved'}),expiration_ttl=3600,metadata={'status':'resolved'})
            await record(self.env,'resolved','Receipt signed and triage confirmed',id)
            return {'id':id,'receipt':receipt,'assessment':assessment}
        return await step.do('seal-incident',deliver)
