"""Explicit JSON RPC over the existing transactional object transport."""
import inspect
import json
import re

RPC_METHOD='HOSHIKORPC'


def rpc(function):
    if not inspect.isfunction(function) or function.__name__.startswith('_'):
        raise TypeError('@rpc requires a public method')
    function.__hoshiko_rpc__=True
    return function


def rpc_request(method,args=(),kwargs=None):
    from ._sdk import Request
    if method!='__describe__' and (not isinstance(method,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',method)):
        raise ValueError('RPC requires a public method name')
    return Request('http://kura/rpc',method=RPC_METHOD,body=json.dumps({'method':method,'args':list(args),'kwargs':kwargs or {}},allow_nan=False).encode())


def invoke_rpc(instance,request,loop):
    payload=json.loads(request.body)
    methods={name for cls in type(instance).__mro__ for name,value in vars(cls).items() if not name.startswith('_') and getattr(value,'__hoshiko_rpc__',False)}
    method=payload.get('method')
    if method=='__describe__': return sorted(methods)
    if method not in methods or not getattr(getattr(instance,method),'__hoshiko_rpc__',False):
        raise ValueError('this method is not exposed with @rpc')
    args,kwargs=payload.get('args',[]),payload.get('kwargs',{})
    if not isinstance(args,list) or not isinstance(kwargs,dict) or not all(isinstance(k,str) for k in kwargs):
        raise ValueError('RPC requires JSON arguments and keyword arguments')
    result=getattr(instance,method)(*args,**kwargs)
    if inspect.isawaitable(result): result=loop.run_until_complete(result)
    # Validate before the invocation commits.
    return json.loads(json.dumps(result,allow_nan=False))
