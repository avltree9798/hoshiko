"""Capabilities govern management access; they are not Python process sandboxing."""
import json
import re

CAPABILITIES={'read','deploy','settings','secrets','storage','queues','invoke','preview','workflow','admin','*'}


class AccessDenied(ValueError):
    pass


class AccessStore:
    def __init__(self,conn):
        self.conn=conn
        conn.execute('CREATE TABLE IF NOT EXISTS access_grants (principal TEXT PRIMARY KEY, policy TEXT NOT NULL)')
    @staticmethod
    def validate(principal,policy):
        if not isinstance(principal,str) or not re.fullmatch(r'(?:user|token):[A-Za-z0-9._-]{1,128}',principal): raise ValueError('invalid principal')
        if not isinstance(policy,dict) or len(policy)>100: raise ValueError('policy must map application names to capabilities')
        for app,grants in policy.items():
            if not isinstance(app,str) or (app!='*' and not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}',app)) or not isinstance(grants,list) or not all(isinstance(v,str) and v in CAPABILITIES for v in grants):
                raise ValueError('invalid application or capability grant')
    def set(self,principal,policy):
        self.validate(principal,policy)
        self.conn.execute('INSERT OR REPLACE INTO access_grants VALUES (?,?)',(principal,json.dumps(policy)))
    def remove(self,principal):
        self.conn.execute('DELETE FROM access_grants WHERE principal=?',(principal,))
    def get(self,principal):
        if principal is None or principal.startswith('owner:'): return {'*':['*']}
        row=self.conn.execute('SELECT policy FROM access_grants WHERE principal=?',(principal,)).fetchone()
        if row: return json.loads(row[0])
        # Legacy operator tokens remain full control. Dashboard members begin read-only.
        return {'*':['*']} if principal.startswith('token:') else {'*':['read']}
    def allowed(self,principal,app,capability):
        policy=self.get(principal)
        scopes=set(policy.get('*',[]))|set(policy.get(app,[]))
        table=self.conn.execute("SELECT name FROM sqlite_master WHERE name='preview_environments'").fetchone()
        if table:
            parent=self.conn.execute('SELECT parent FROM preview_environments WHERE app=?',(app,)).fetchone()
            if parent: scopes |= set(policy.get(parent[0],[]))
        return '*' in scopes or capability in scopes
    def require(self,principal,app,capability):
        if not self.allowed(principal,app,capability): raise AccessDenied(f'permission denied: {capability} access to {app or "this server"} is required')
    def authorize(self,principal,operation,request,sup):
        if principal is None or principal.startswith('owner:'): return
        if operation in ('catalog_manage','resource_explore','release_manage','developer_manage'): return  # ResourceAPI checks resource grants.
        app=request.get('app')
        if operation in ('status','health','token_list'): return
        if operation in ('token_create','token_revoke') and isinstance(principal,str) and principal.startswith('user:'):
            return  # _mgmt_op enforces the member's own token-name prefix and policy subset.
        if operation=='access_manage' and request.get('action','get')=='get' and request.get('principal')==principal and isinstance(principal,str) and principal.startswith('user:'):
            return
        if operation=='upload_ticket' or (operation=='job_deploy' and request.get('source')=='upload' and not app):
            if self.allowed(principal,'*','deploy') or any(self.allowed(principal,name,'deploy') for name in sup.user_apps()): return
            raise AccessDenied('permission denied: deploy access to an application is required')
        if operation=='job_poll':
            job=sup.jobs.get(request.get('id',''))
            resource=getattr(job,'resource',None)
            if resource:
                from ._resource_api import ResourceAPI
                ResourceAPI(sup).require(sup.catalog.get(resource),principal,'read');return
            app=getattr(job,'app',None)
            if app: self.require(principal,app,'read');return
        capability={
            'configuration_get':'read','metrics_get':'read','workspace_info':'read','workspace_read':'read',
            'logs_since':'read','configuration_deploy':'settings','workspace_write':'deploy','workspace_delete':'deploy',
            'workspace_reset':'deploy','job_deploy':'deploy','rollback':'deploy','deploy':'deploy',
            'secret_list':'secrets','secret_put':'secrets','secret_delete':'secrets','db_execute':'storage',
            'resource_manage':'storage','queue_manage':'queues','cache_manage':'storage','playground_request':'invoke',
            'rpc_manage':'invoke','trigger_scheduled':'invoke','preview_manage':'preview','workflow_manage':'workflow',
        }.get(operation,'admin')
        if operation in ('resource_manage','queue_manage','cache_manage') and request.get('action','list') in ('list','get'):
            capability='read'
        if not app: app='*'
        self.require(principal,app,capability)
