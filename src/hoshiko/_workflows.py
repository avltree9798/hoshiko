"""Durable named-step workflows with restart recovery and bounded JSON journals."""
from __future__ import annotations

import asyncio
import inspect
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from types import SimpleNamespace

from ._bindings import _resource


def json_value(value):
    encoded=json.dumps(value,allow_nan=False,separators=(',',':'))
    if len(encoded.encode())>16384: raise ValueError('workflow values are limited to 16 KiB of JSON')
    return encoded


def name_value(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}',value): raise ValueError('invalid workflow run or step name')
    return value


class WorkflowStore:
    def __init__(self,path):
        self.conn=sqlite3.connect(path,check_same_thread=False)
        self.lock=threading.RLock()
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS workflow_runs (
          namespace TEXT,id TEXT,params TEXT,status TEXT,output TEXT,error TEXT,created REAL,updated REAL,
          wake REAL,attempt INTEGER,lease TEXT,version INTEGER,PRIMARY KEY(namespace,id));
        CREATE INDEX IF NOT EXISTS workflow_due ON workflow_runs(namespace,status,wake);
        CREATE TABLE IF NOT EXISTS workflow_steps (
          namespace TEXT,run TEXT,name TEXT,kind TEXT,status TEXT,result TEXT,error TEXT,attempts INTEGER,wake REAL,created REAL,
          PRIMARY KEY(namespace,run,name));
        ''')
        with self.conn:
            self.conn.execute("UPDATE workflow_runs SET status='pending',lease=NULL WHERE status='running'")
    def namespace(self,app_id,binding,spec):
        """Stable workflow IDs, with transactional adoption of legacy alias journals."""
        target='@id:'+spec['id'] if spec.get('id') else spec['class']
        ns=app_id+':workflow:'+hashlib.sha256(target.encode()).hexdigest()[:32]
        with self.lock:
            self.conn.execute('CREATE TABLE IF NOT EXISTS workflow_identities(app TEXT,target TEXT,namespace TEXT,PRIMARY KEY(app,target))')
            self.conn.execute('CREATE TABLE IF NOT EXISTS workflow_aliases(app TEXT,binding TEXT,namespace TEXT,PRIMARY KEY(app,binding))')
            if 'target' not in {row[1] for row in self.conn.execute('PRAGMA table_info(workflow_aliases)')}:
                self.conn.execute('ALTER TABLE workflow_aliases ADD COLUMN target TEXT')
            self.conn.execute('BEGIN IMMEDIATE')
            try:
                row=self.conn.execute('SELECT namespace FROM workflow_identities WHERE app=? AND target=?',(app_id,target)).fetchone()
                alias=self.conn.execute('SELECT namespace,target FROM workflow_aliases WHERE app=? AND binding=?',(app_id,binding)).fetchone()
                if row: ns=row[0]
                elif alias and not (target.startswith('@id:') and alias[1] and alias[1].startswith('@id:') and alias[1]!=target): ns=alias[0]
                else:
                    legacy=app_id+':'+binding
                    self.conn.execute('UPDATE workflow_runs SET namespace=? WHERE namespace=?',(ns,legacy))
                    self.conn.execute('UPDATE workflow_steps SET namespace=? WHERE namespace=?',(ns,legacy))
                self.conn.execute('INSERT OR IGNORE INTO workflow_identities VALUES(?,?,?)',(app_id,target,ns))
                self.conn.execute('INSERT OR REPLACE INTO workflow_aliases(app,binding,namespace,target) VALUES(?,?,?,?)',(app_id,binding,ns,target))
                self.conn.execute('COMMIT')
            except BaseException:
                self.conn.execute('ROLLBACK');raise
        return ns
    def close(self):
        with self.lock: self.conn.close()
    def _run(self,ns,id):
        row=self.conn.execute('SELECT params,status,output,error,created,updated,wake,attempt,lease,version FROM workflow_runs WHERE namespace=? AND id=?',(ns,id)).fetchone()
        if row is None: raise ValueError('workflow run does not exist')
        return dict(zip(('params','status','output','error','created_at','updated_at','wake_at','attempt','lease','version'),row))
    def claim(self,ns,version):
        with self.lock,self.conn:
            row=self.conn.execute("SELECT id FROM workflow_runs WHERE namespace=? AND status IN ('pending','sleeping') AND wake<=? ORDER BY created LIMIT 1",(ns,time.time())).fetchone()
            if not row: return None
            run=self._run(ns,row[0])
            if run['version']!=version:
                self.conn.execute("UPDATE workflow_runs SET status='blocked',error='Deployment changed. Review step compatibility and explicitly resume this run.' WHERE namespace=? AND id=?",(ns,row[0]))
                return None
            lease=uuid.uuid4().hex
            self.conn.execute("UPDATE workflow_runs SET status='running',lease=?,attempt=attempt+1,updated=? WHERE namespace=? AND id=?",(lease,time.time(),ns,row[0]))
            return {'id':row[0],'params':json.loads(run['params']),'lease':lease,'attempt':run['attempt']+1}
    async def run(self,namespace,op,args,body):
        return await asyncio.to_thread(self.operate,namespace,op,args)
    def operate(self,ns,op,args):
        with self.lock,self.conn:
            now=time.time()
            if op=='list':
                limit=args.get('limit',50)
                if type(limit) is not int or not 1<=limit<=100: raise ValueError('limit must be 1–100')
                rows=self.conn.execute('SELECT id,status,error,created,updated,attempt,version FROM workflow_runs WHERE namespace=? AND id>? ORDER BY id LIMIT ?',(ns,args.get('cursor') or '',limit+1)).fetchall()
                return {'items':[dict(zip(('id','status','error','created_at','updated_at','attempt','version'),r)) for r in rows[:limit]],'cursor':rows[limit-1][0] if len(rows)>limit else None,'has_more':len(rows)>limit},b''
            id=name_value(args.get('id'))
            if op=='create':
                params=json_value(args.get('params',{}))
                old=self.conn.execute('SELECT params FROM workflow_runs WHERE namespace=? AND id=?',(ns,id)).fetchone()
                if old and json.loads(old[0])!=json.loads(params): raise ValueError('run ID is already used with different parameters')
                self.conn.execute("INSERT OR IGNORE INTO workflow_runs VALUES (?,?,?,'pending',NULL,NULL,?,?,0,0,NULL,?)",(ns,id,params,now,now,args['version']))
                return {'id':id},b''
            run=self._run(ns,id)
            if op=='get':
                run['params']=json.loads(run['params']);output=run.pop('output');run['result']=json.loads(output) if output is not None else None;run.pop('lease')
                rows=self.conn.execute('SELECT name,kind,status,result,error,attempts,wake FROM workflow_steps WHERE namespace=? AND run=? ORDER BY created,name',(ns,id)).fetchall()
                steps=[dict(zip(('name','kind','status','result','error','attempts','wake_at'),r)) for r in rows]
                for step in steps: step['result']=json.loads(step['result']) if step['result'] is not None else None
                return {'run':dict(run,id=id),'steps':steps},b''
            if op=='cancel':
                if run['status'] not in ('completed','failed','cancelled'):
                    self.conn.execute("UPDATE workflow_runs SET status='cancelled',lease=NULL,updated=? WHERE namespace=? AND id=?",(now,ns,id))
                return {'id':id},b''
            if op=='retry':
                if run['status'] not in ('failed','blocked'): raise ValueError('only failed or blocked runs can be resumed')
                self.conn.execute("UPDATE workflow_runs SET status='pending',error=NULL,wake=0,lease=NULL,version=?,updated=? WHERE namespace=? AND id=?",(args['version'],now,ns,id))
                self.conn.execute("UPDATE workflow_steps SET attempts=0,error=NULL WHERE namespace=? AND run=? AND status='failed'",(ns,id))
                return {'id':id},b''
            if run['status']!='running' or run['lease']!=args.get('lease'): raise ValueError('workflow invocation lease is no longer valid')
            if op in ('finish','fail'):
                result=json_value(args.get('result')) if op=='finish' else None
                self.conn.execute('UPDATE workflow_runs SET status=?,output=?,error=?,updated=?,lease=NULL WHERE namespace=? AND id=?',('completed' if op=='finish' else 'failed',result,str(args.get('error',''))[:2000] if op=='fail' else None,now,ns,id))
                return {'id':id},b''
            name=name_value(args.get('name'))
            row=self.conn.execute('SELECT kind,status,result,error,attempts,wake FROM workflow_steps WHERE namespace=? AND run=? AND name=?',(ns,id,name)).fetchone()
            if op=='step_get':
                if row and row[0]=='sleep' and row[5]<=now:
                    self.conn.execute("UPDATE workflow_steps SET status='completed' WHERE namespace=? AND run=? AND name=?",(ns,id,name))
                    row=(row[0],'completed',row[2],row[3],row[4],row[5])
                return {'step':None if row is None else {'kind':row[0],'status':row[1],'result':json.loads(row[2]) if row[2] else None,'attempts':row[4]},'result':json.loads(row[2]) if row and row[2] else None},b''
            count=self.conn.execute('SELECT count(*) FROM workflow_steps WHERE namespace=? AND run=?',(ns,id)).fetchone()[0]
            if row is None and count>=64: raise ValueError('a workflow holds at most 64 named steps')
            if op=='step_complete':
                if row and row[0]!='do': raise ValueError('step name already belongs to a sleep')
                value=json_value(args.get('result'))
                self.conn.execute("INSERT INTO workflow_steps VALUES (?,?,?,'do','completed',?,NULL,0,0,?) ON CONFLICT(namespace,run,name) DO UPDATE SET status='completed',result=excluded.result,error=NULL",(ns,id,name,value,now))
                return {},b''
            if op=='sleep':
                seconds=args.get('seconds')
                if not isinstance(seconds,(int,float)) or isinstance(seconds,bool) or not 0<=seconds<=31536000: raise ValueError('sleep duration must be 0–31536000 seconds')
                if row and row[0]!='sleep': raise ValueError('step name already belongs to an operation')
                wake=row[5] if row else now+seconds
                self.conn.execute("INSERT OR IGNORE INTO workflow_steps VALUES (?,?,?,'sleep','waiting',NULL,NULL,0,?,?)",(ns,id,name,wake,now))
            elif op=='step_failed':
                retries=args.get('retries',3);delay=args.get('delay',1)
                if type(retries) is not int or not 0<=retries<=10 or not isinstance(delay,(int,float)) or not 0<=delay<=43200: raise ValueError('invalid workflow retry policy')
                attempts=(row[4] if row else 0)+1
                error=str(args.get('error','Step failed'))[:2000]
                self.conn.execute("INSERT INTO workflow_steps VALUES (?,?,?,'do','failed',NULL,?,?,0,?) ON CONFLICT(namespace,run,name) DO UPDATE SET attempts=excluded.attempts,error=excluded.error,status='failed'",(ns,id,name,error,attempts,now))
                if attempts>retries:
                    self.conn.execute("UPDATE workflow_runs SET status='failed',error=?,lease=NULL,updated=? WHERE namespace=? AND id=?",(error,now,ns,id))
                    return {},b''
                wake=now+delay*2**(attempts-1)
            else: raise ValueError('unknown workflow operation')
            self.conn.execute("UPDATE workflow_runs SET status='sleeping',wake=?,lease=NULL,updated=? WHERE namespace=? AND id=?",(wake,now,ns,id))
            return {},b''


class Workflow:
    def __init__(self,env): self.env=env
    async def run(self,event,step): raise NotImplementedError


class WorkflowSuspended(BaseException): pass


class WorkflowBinding:
    def __init__(self,binding,transport): self.binding,self.transport=binding,transport
    async def create(self,id,params=None):
        await _resource(self.transport,'workflow',self.binding,'create',{'id':id,'params':{} if params is None else params})
        return WorkflowInstance(self,id)
    def get(self,id): return WorkflowInstance(self,name_value(id))


class WorkflowInstance:
    def __init__(self,binding,id): self.binding,self.id=binding,id
    async def status(self):
        meta,_=await _resource(self.binding.transport,'workflow',self.binding.binding,'get',{'id':self.id})
        return meta['run']


class WorkflowStep:
    def __init__(self,transport,binding,id,lease): self.transport,self.binding,self.id,self.lease=transport,binding,id,lease
    async def call(self,op,**args):
        meta,_=await _resource(self.transport,'workflow',self.binding,op,{'id':self.id,'lease':self.lease,**args})
        return meta
    async def do(self,name,callback,*,retries=3,delay=1):
        state=(await self.call('step_get',name=name))['step']
        if state:
            if state['kind']!='do': raise ValueError('step name was already used by a sleep')
            if state['status']=='completed': return state['result']
        try:
            value=callback()
            if inspect.isawaitable(value): value=await value
            json_value(value)
        except Exception as exc:
            await self.call('step_failed',name=name,error=f'{type(exc).__name__}: {exc}',retries=retries,delay=delay)
            raise WorkflowSuspended from None
        await self.call('step_complete',name=name,result=value)
        return value
    async def sleep(self,name,seconds):
        state=(await self.call('step_get',name=name))['step']
        if state:
            if state['kind']!='sleep': raise ValueError('step name was already used by an operation')
            if state['status']=='completed': return
        await self.call('sleep',name=name,seconds=seconds)
        raise WorkflowSuspended


async def execute_workflow(worker,header):
    spec=worker.cfg['manifest']['workflows'][header['binding']]
    from ._child import import_target
    cls=import_target(spec['class'])
    if not issubclass(cls,Workflow): raise TypeError('workflow class must extend hoshiko.Workflow')
    step=WorkflowStep(worker,header['binding'],header['run_id'],header['lease'])
    try:
        result=await cls(worker.env).run(SimpleNamespace(id=header['run_id'],params=header['params'],attempt=header['attempt']),step)
        await step.call('finish',result=result)
    except WorkflowSuspended:
        pass
