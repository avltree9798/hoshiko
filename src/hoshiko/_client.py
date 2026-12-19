"""Standalone generated-client source; uses only Python's standard library."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any,Literal,TypedDict
from urllib.parse import urlsplit


class Release(TypedDict):
    id:str
    app:str
    name:str
    status:str
    version:int|None
    base_version:int


class Job(TypedDict):
    id:str
    done:bool
    ok:bool
    count:int
    messages:list[str]
    result:dict[str,Any]|None
    error:str|None


class ClientError(RuntimeError):pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


class HoshikoClient:
    def __init__(self,base_url:str,token:str|None=None,timeout:float=30):
        parts=urlsplit(base_url)
        if parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError('give an HTTP(S) admin URL without credentials, query or fragment')
        if parts.scheme!='https' and parts.hostname not in ('localhost','127.0.0.1','::1'):
            raise ValueError('use HTTPS for a remote admin URL')
        self.base_url=base_url.rstrip('/');self.token=token or os.environ.get('HOSHIKO_TOKEN','');self.timeout=timeout
        if not self.token:raise ValueError('provide a token or HOSHIKO_TOKEN')
        self._opener=urllib.request.build_opener(_NoRedirect())

    def _request(self,path:str,payload:dict[str,Any]|None=None)->dict[str,Any]:
        data=json.dumps(payload).encode() if payload is not None else None
        req=urllib.request.Request(self.base_url+path,data=data,headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        try:
            with self._opener.open(req,timeout=self.timeout) as response:
                raw=response.read(2*1024*1024+1)
        except urllib.error.HTTPError as exc:
            raise ClientError('Hoshiko HTTP '+str(exc.code)) from None
        if len(raw)>2*1024*1024:raise ClientError('response exceeds 2 MiB')
        result=json.loads(raw)
        if not isinstance(result,dict):raise ClientError('expected an object response')
        return result

    def call(self,feature:str,payload:dict[str,Any])->dict[str,Any]:
        if feature not in ('releases','catalog','explorer','resources','queues','cache','rpc','playground','previews','workflows','access','developer'):raise ValueError('unknown platform feature')
        return self._request('/api/platform/'+feature,payload)

    def releases(self,app:str,limit:int=30,cursor:str|None=None)->dict[str,Any]:
        return self.call('releases',dict(app=app,action='list',limit=limit,**({'cursor':cursor} if cursor else {})))

    def create_release(self,app:str,name:str,notes:str='',request_key:str|None=None)->Release:
        return self.call('releases',dict(app=app,action='create',name=name,notes=notes,**({'request_key':request_key} if request_key else {})))

    def release(self,app:str,id:str)->Release:
        return self.call('releases',dict(app=app,action='get',id=id))

    def release_operation(self,app:str,id:str,action:Literal['build','verify','promote','rollback'],expected_version:int|None=None)->dict[str,str]:
        if action not in ('build','verify','promote','rollback'):raise ValueError('unknown release operation')
        if action in ('promote','rollback') and expected_version is None:raise ValueError('expected_version is required')
        return self.call('releases',dict(app=app,id=id,action=action,**({'expected_version':expected_version} if expected_version is not None else {})))

    def job(self,id:str,after:int=0)->Job:
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',id) or type(after) is not int or after<0:raise ValueError('invalid job ID or offset')
        return self._request('/api/jobs/'+id+'?after='+str(after))
