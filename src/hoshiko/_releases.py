"""Durable release records, bounded history, and validated readiness checks."""
from __future__ import annotations

import json
import hashlib
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from ._resources import _cursor,_uncursor

BUSY={'building','checking','promoting','rolling_back'}


def artifact_digest(root):
    """Identity of every source/asset byte, excluding interpreter caches."""
    root=Path(root)
    digest=hashlib.sha256()
    for directory,dirs,files in os.walk(root):
        dirs[:]=sorted(d for d in dirs if d!='__pycache__')
        for name in sorted(dirs+files):
            if (Path(directory)/name).is_symlink():raise ValueError('release artifact contains a symbolic link')
        for name in sorted(files):
            path=Path(directory)/name
            if path.suffix in ('.pyc','.pyo'):continue
            relative=path.relative_to(root).as_posix().encode()
            digest.update(len(relative).to_bytes(4,'big'));digest.update(relative)
            digest.update(path.stat().st_size.to_bytes(8,'big'))
            with path.open('rb') as stream:
                for block in iter(lambda:stream.read(65536),b''):digest.update(block)
    return digest.hexdigest()


def validate_checks(value):
    if not isinstance(value,list) or not 1<=len(value)<=5: raise ValueError('configure 1–5 readiness checks')
    checks=[]
    for check in value:
        if not isinstance(check,dict) or set(check)-{'path','status'}: raise ValueError('checks accept path and status only')
        path=check.get('path');status=check.get('status',200)
        if not isinstance(path,str) or len(path)>2048 or not path.startswith('/') or path.startswith('//') or '\\' in path or any(ord(c)<32 for c in path) or urlsplit(path).fragment or urlsplit(path).netloc:
            raise ValueError('check path must be a relative application path without a fragment')
        if type(status) is not int or not 200<=status<=499: raise ValueError('expected status must be an integer from 200 to 499')
        checks.append(dict(path=path,status=status))
    return checks


def metadata(fields):
    name=fields.get('name');notes=fields.get('notes','');commit=fields.get('commit','')
    if not isinstance(name,str) or not 1<=len(name.strip())<=80 or any(ord(c)<32 for c in name): raise ValueError('release name must contain 1–80 printable characters')
    if not isinstance(notes,str) or len(notes)>4000: raise ValueError('release notes must fit within 4000 characters')
    if not isinstance(commit,str) or (commit and not re.fullmatch(r'[0-9a-fA-F]{7,64}',commit)): raise ValueError('commit must be a 7–64 character hexadecimal revision')
    return dict(name=name.strip(),notes=notes,commit=commit.lower(),checks=validate_checks(fields.get('checks',[{'path':'/health','status':200}])))


class ReleaseStore:
    def __init__(self,conn):
        self.conn=conn
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS releases(id TEXT PRIMARY KEY,app TEXT NOT NULL,name TEXT NOT NULL,
                created REAL NOT NULL,request_key TEXT,intent TEXT NOT NULL,data TEXT NOT NULL,
                UNIQUE(app,name),UNIQUE(app,request_key));
            CREATE INDEX IF NOT EXISTS release_history ON releases(app,created,id);
            CREATE TABLE IF NOT EXISTS release_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                release_id TEXT NOT NULL,state TEXT NOT NULL,actor TEXT,at REAL NOT NULL,message TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS release_event_history ON release_events(release_id,seq);
        ''')
        for rid,data in conn.execute('SELECT id,data FROM releases').fetchall():
            if json.loads(data)['status'] in BUSY:
                self.transition(rid,'failed','system',error='Operation interrupted by supervisor restart; review and retry.')

    def create(self,app,base_version,fields,actor):
        values=metadata(fields);key=fields.get('request_key')
        if key is not None and (not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,128}',key)): raise ValueError('invalid request_key')
        intent=json.dumps(values,sort_keys=True)
        if key:
            old=self.conn.execute('SELECT id,intent FROM releases WHERE app=? AND request_key=?',(app,key)).fetchone()
            if old:
                if old[1]!=intent: raise ValueError('request_key reused for different release metadata')
                return self.get(app,old[0])
        if self.conn.execute('SELECT 1 FROM releases WHERE app=? AND name=?',(app,values['name'])).fetchone(): raise ValueError('this release name already exists')
        rid=uuid.uuid4().hex;now=time.time()
        data=dict(id=rid,app=app,base_version=base_version,version=None,previous_version=None,status='draft',
                  created_at=now,updated_at=now,created_by=actor,error=None,check_results=[],**values)
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            self.conn.execute('INSERT INTO releases VALUES(?,?,?,?,?,?,?)',(rid,app,values['name'],now,key,intent,json.dumps(data)))
            self.conn.execute('INSERT INTO release_events(release_id,state,actor,at,message) VALUES(?,?,?,?,?)',(rid,'draft',actor,now,'Release created'))
            self.conn.execute('COMMIT')
        except BaseException:self.conn.execute('ROLLBACK');raise
        return self.get(app,rid)

    def get(self,app,rid):
        row=self.conn.execute('SELECT data FROM releases WHERE id=? AND app=?',(rid,app)).fetchone()
        if row is None: raise ValueError('unknown release for this application')
        data=json.loads(row[0])
        data['events']=[dict(state=r[0],actor=r[1],at=r[2],message=r[3]) for r in reversed(self.conn.execute('SELECT state,actor,at,message FROM release_events WHERE release_id=? ORDER BY seq DESC LIMIT 100',(rid,)).fetchall())]
        return data

    def bind_job(self,rid,job):
        row=self.conn.execute('SELECT data FROM releases WHERE id=?',(rid,)).fetchone()
        if row is None:raise ValueError('unknown release')
        data=json.loads(row[0]);data['job_id']=job
        self.conn.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(data),rid))

    def transition(self,rid,state,actor,**updates):
        allowed={'version','previous_version','error','check_results','artifact_digest','verified_version','verified_secrets','schema_before','promoted_at','rollback_blockers'}
        if set(updates)-allowed: raise ValueError('unknown release update')
        row=self.conn.execute('SELECT data FROM releases WHERE id=?',(rid,)).fetchone()
        if row is None: raise ValueError('unknown release')
        data=json.loads(row[0]);data.update(updates,status=state,updated_at=time.time())
        self.conn.execute('BEGIN IMMEDIATE')
        try:
            self.conn.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(data),rid))
            self.conn.execute('INSERT INTO release_events(release_id,state,actor,at,message) VALUES(?,?,?,?,?)',(rid,state,actor,data['updated_at'],(updates.get('error') or state.replace('_',' ').capitalize())[:2000]))
            self.conn.execute('COMMIT')
        except BaseException:self.conn.execute('ROLLBACK');raise
        return self.get(data['app'],rid)

    def page(self,app,limit,cursor=None):
        stamp=1e30;rid='~'
        if cursor:
            try:
                parsed=json.loads(_uncursor(cursor));stamp,rid=parsed
                if type(stamp) not in (int,float) or not isinstance(rid,str) or not re.fullmatch(r'[a-f0-9]{32}',rid):raise ValueError
            except (ValueError,TypeError):raise ValueError('invalid release cursor') from None
        rows=self.conn.execute('SELECT data FROM releases WHERE app=? AND (created,id)<(?,?) ORDER BY created DESC,id DESC LIMIT ?',(app,stamp,rid,limit+1)).fetchall()
        items=[json.loads(r[0]) for r in rows[:limit]];more=len(rows)>limit
        return dict(items=items,has_more=more,cursor=_cursor(json.dumps([items[-1]['created_at'],items[-1]['id']])) if more else None)
