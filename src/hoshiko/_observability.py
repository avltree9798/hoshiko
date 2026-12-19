"""Bounded persistent traces and redacted error groups for the local runtime."""
from __future__ import annotations
import asyncio
from collections import OrderedDict
import hashlib
import json
import re
import sqlite3
import time
import uuid
from ._resources import _cursor,_uncursor


def redact(value,secrets=()):
    text=str(value)[:16384]
    for secret in sorted((str(v) for v in secrets if v),key=len,reverse=True):text=text.replace(secret,'[REDACTED]')
    return re.sub(r'(?i)((?:password|authorization|api[_-]?key|token|secret)\s*[=:]\s*)([^\s,;]+)',r'\1[REDACTED]',text)[:16384]


class Observability:
    def __init__(self,path,secret_provider=None):
        self.conn=sqlite3.connect(path,autocommit=True);self.secret_provider=secret_provider or (lambda app:[]);self.contexts=OrderedDict()
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.executescript('''CREATE TABLE IF NOT EXISTS spans(id TEXT PRIMARY KEY,trace TEXT,app TEXT,started REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace,started);CREATE INDEX IF NOT EXISTS spans_app ON spans(app,started);
        CREATE TABLE IF NOT EXISTS span_relations(span_id TEXT,trace_id TEXT,PRIMARY KEY(span_id,trace_id));
        CREATE INDEX IF NOT EXISTS span_relation_trace ON span_relations(trace_id);
        CREATE TABLE IF NOT EXISTS trace_links(kind TEXT,key TEXT,created REAL,data TEXT,PRIMARY KEY(kind,key));
        CREATE TABLE IF NOT EXISTS error_groups(id TEXT PRIMARY KEY,app TEXT,last REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS errors_app ON error_groups(app,last);
        CREATE TABLE IF NOT EXISTS error_occurrences(id TEXT PRIMARY KEY,group_id TEXT,created REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS occurrences_group ON error_occurrences(group_id,created);''')
        self.conn.execute('INSERT OR IGNORE INTO span_relations SELECT id,trace FROM spans')
        # Interrupted spans are evidence, not indefinitely running operations.
        for sid,raw in self.conn.execute('SELECT id,data FROM spans WHERE json_extract(data,\'$.ended_at\') IS NULL').fetchall():
            data=json.loads(raw);data.update(ended_at=time.time(),status='interrupted',error=True);self.conn.execute('UPDATE spans SET data=? WHERE id=?',(json.dumps(data),sid))

    def start(self,app,version,kind,name,parent=None,request_id=None,links=None):
        if not isinstance(parent,dict) or not re.fullmatch('[a-f0-9]{32}',str(parent.get('trace_id',''))) or not re.fullmatch('[a-f0-9]{16}',str(parent.get('span_id',''))):parent=None
        trace=parent['trace_id'] if parent else request_id if isinstance(request_id,str) and re.fullmatch('[a-f0-9]{32}',request_id) else uuid.uuid4().hex
        span={'span_id':uuid.uuid4().hex[:16],'trace_id':trace,'parent_id':parent['span_id'] if parent else None,'app':app,'version':version,'kind':kind,'name':redact(name,self.secret_provider(app))[:200],'started_at':time.time(),'ended_at':None,'status':'running','error':False,'request_id':request_id,'links':[]}
        inherited=links if links is not None else (parent or {}).get('links',[])
        if not isinstance(inherited,list):inherited=[]
        linked={}
        for context in inherited[:100]:
            if not isinstance(context,dict):continue
            nested=context.get('links') if isinstance(context.get('links'),list) else []
            for item in [context,*nested[:100]]:
                if isinstance(item,dict) and re.fullmatch('[a-f0-9]{32}',str(item.get('trace_id',''))) and re.fullmatch('[a-f0-9]{16}',str(item.get('span_id',''))):linked[(item['trace_id'],item['span_id'])]={'trace_id':item['trace_id'],'span_id':item['span_id']}
        span['links']=list(linked.values())[:100]
        self.conn.execute('INSERT INTO spans VALUES(?,?,?,?,?)',(span['span_id'],trace,app,span['started_at'],json.dumps(span)))
        self.conn.executemany('INSERT OR IGNORE INTO span_relations VALUES(?,?)',[(span['span_id'],tid) for tid in {trace,*[link['trace_id'] for link in span['links']]}])
        if request_id:
            self.contexts[request_id]=span.copy();self.contexts.move_to_end(request_id)
            while len(self.contexts)>10000:self.contexts.popitem(last=False)
        return span

    def context(self,request_id):return self.contexts.get(request_id)

    def finish(self,span,status='ok'):
        if not span:return
        failed=(type(status) is int and status>=500) or status not in ('ok','committed','success',None) and not type(status) is int
        span.update(ended_at=time.time(),status=status,error=bool(failed));span['duration_ms']=round((span['ended_at']-span['started_at'])*1000,3)
        self.conn.execute('UPDATE spans SET data=? WHERE id=?',(json.dumps(span),span['span_id']))

    async def capture(self,app,version,kind,name,work,parent=None,request_id=None):
        span=self.start(app,version,kind,name,parent or self.context(request_id),request_id=request_id)
        try:
            result=await work();meta=result[0] if isinstance(result,tuple) else result
            status=(meta.get('response') or {}).get('status',meta.get('outcome','ok')) if isinstance(meta,dict) else 'ok'
            self.finish(span,status);return result
        except BaseException:self.finish(span,'error');raise

    def link(self,kind,key,context):
        if not context:return
        value={k:context.get(k) for k in ('trace_id','span_id','app','version','links')}
        # Idempotent workflow creation preserves the originating invocation.
        self.conn.execute('INSERT OR IGNORE INTO trace_links VALUES(?,?,?,?)',(kind,str(key),time.time(),json.dumps(value)))

    def parent(self,kind,key):
        row=self.conn.execute('SELECT data FROM trace_links WHERE kind=? AND key=?',(kind,str(key))).fetchone()
        return json.loads(row[0]) if row else None

    def list_traces(self,app,limit=50,cursor=None):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('limit must be 1–100')
        stamp=1e30;trace='~'
        if cursor:
            try:stamp,trace=json.loads(_uncursor(cursor));stamp=float(stamp)
            except (TypeError,ValueError):raise ValueError('invalid trace cursor') from None
        rows=self.conn.execute('SELECT trace,min(started),count(*),sum(json_extract(data,\'$.error\')) FROM spans WHERE app=? GROUP BY trace HAVING (min(started),trace)<(?,?) ORDER BY min(started) DESC,trace DESC LIMIT ?',(app,stamp,trace,limit+1)).fetchall()
        items=[]
        for tid,started,count,errors in rows[:limit]:
            first=json.loads(self.conn.execute('SELECT data FROM spans WHERE trace=? AND app=? ORDER BY started LIMIT 1',(tid,app)).fetchone()[0]);items.append({'trace_id':tid,'started_at':started,'name':first['name'],'version':first['version'],'spans':count,'errors':errors or 0})
        more=len(rows)>limit
        return {'items':items,'has_more':more,'cursor':_cursor(json.dumps([rows[limit-1][1],rows[limit-1][0]])) if more else None}

    def trace(self,tid,allowed_apps):
        if not isinstance(tid,str) or not re.fullmatch('[a-f0-9]{32}',tid):raise ValueError('invalid trace ID')
        spans=[json.loads(row[0]) for row in self.conn.execute('SELECT spans.data FROM spans JOIN span_relations ON spans.id=span_relations.span_id WHERE span_relations.trace_id=? ORDER BY spans.started LIMIT 1000',(tid,))]
        allowed=set(allowed_apps);spans=[span for span in spans if span['app'] in allowed]
        if not spans:raise ValueError('unknown trace for these applications')
        return {'trace_id':tid,'spans':spans,'retention_days':7}

    def record_error(self,entry,context=None,secrets=()):
        context=context or {};app=entry.get('app') or context.get('app')
        if not app or app=='hoshiko-console':return None
        secrets=list(secrets)+list(self.secret_provider(app));message=redact(entry.get('msg','Application error'),secrets);stack=redact(entry.get('exc',''),secrets);error=redact(entry.get('error',''),secrets)
        match=re.search(r'(?m)^([A-Za-z_][\w.]*(?:Error|Exception))\s*:',stack)
        kind=match.group(1) if match else entry.get('outcome') or 'RuntimeError'
        frames=re.findall(r'File "([^"\n]+)", line \d+, in ([^\n]+)',stack)
        normalized='|'.join(path.rsplit('/',1)[-1]+':'+function for path,function in frames[-8:])
        gid=hashlib.sha256((app+'|'+kind+'|'+re.sub(r'\d+','#',message)+'|'+normalized).encode()).hexdigest();now=time.time()
        row=self.conn.execute('SELECT data FROM error_groups WHERE id=?',(gid,)).fetchone();version=entry.get('version') or context.get('version')
        group=json.loads(row[0]) if row else {'id':gid,'app':app,'message':message,'type':kind,'first_seen':now,'count':0,'versions':[]}
        group.update(last_seen=now,count=group['count']+1,status='open')
        if type(version) is int:group['versions']=sorted(set(group['versions']+[version]))[-50:]
        occurrence={'id':uuid.uuid4().hex,'time':now,'version':version,'trace_id':entry.get('trace_id') or context.get('trace_id'),'span_id':entry.get('span_id') or context.get('span_id'),'message':message,'error':error,'stack':stack}
        self.conn.execute('INSERT OR REPLACE INTO error_groups VALUES(?,?,?,?)',(gid,app,now,json.dumps(group)))
        self.conn.execute('INSERT INTO error_occurrences VALUES(?,?,?,?)',(occurrence['id'],gid,now,json.dumps(occurrence)));return group

    def list_errors(self,app,limit=50,state='open'):
        if state not in ('open','resolved','all') or type(limit) is not int or not 1<=limit<=100:raise ValueError('invalid error filters')
        rows=self.conn.execute("SELECT data FROM error_groups WHERE app=? AND (?='all' OR json_extract(data,'$.status')=?) ORDER BY last DESC LIMIT ?",(app,state,state,limit)).fetchall()
        return {'items':[json.loads(row[0]) for row in rows]}

    def error(self,app,gid):
        row=self.conn.execute('SELECT data FROM error_groups WHERE id=? AND app=?',(gid,app)).fetchone()
        if not row:raise ValueError('unknown error group for this application')
        result=json.loads(row[0]);result['occurrences']=[json.loads(r[0]) for r in self.conn.execute('SELECT data FROM error_occurrences WHERE group_id=? ORDER BY created DESC LIMIT 100',(gid,))];return result

    def resolve(self,app,gid,resolved,actor):
        value=self.error(app,gid);value.pop('occurrences');value.update(status='resolved' if resolved else 'open',updated_by=actor,updated_at=time.time())
        self.conn.execute('UPDATE error_groups SET data=? WHERE id=? AND app=?',(json.dumps(value),gid,app));return value

    async def consume(self,queue):
        while True:
            entry=await queue.get()
            if entry.get('level') not in ('error','critical'):continue
            context=self.context(entry.get('request_id'))
            try:self.record_error(entry,context)
            except (ValueError,sqlite3.Error):pass  # Observability cannot take down application serving.

    def prune(self):
        cutoff=time.time()-7*86400
        for table,field in (('spans','started'),('trace_links','created'),('error_occurrences','created'),('error_groups','last')):self.conn.execute(f'DELETE FROM {table} WHERE {field}<?',(cutoff,))
        self.conn.execute('DELETE FROM spans WHERE id IN (SELECT id FROM spans ORDER BY started DESC LIMIT -1 OFFSET 100000)')
        self.conn.execute('DELETE FROM error_occurrences WHERE id IN (SELECT id FROM error_occurrences ORDER BY created DESC LIMIT -1 OFFSET 100000)')
        self.conn.execute('DELETE FROM error_groups WHERE id IN (SELECT id FROM error_groups ORDER BY last DESC LIMIT -1 OFFSET 10000)')
        self.conn.execute('DELETE FROM span_relations WHERE span_id NOT IN (SELECT id FROM spans)')
        self.conn.execute('DELETE FROM trace_links WHERE rowid IN (SELECT rowid FROM trace_links ORDER BY created DESC LIMIT -1 OFFSET 100000)')

    def close(self):self.conn.close()
