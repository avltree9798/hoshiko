"""Portable management schemas, standalone clients, binding stubs and completion."""
import json
import keyword
from importlib import resources

ACTIONS={
    'releases':['list','get','create','build','verify','promote','rollback'],
    'catalog':['list','get','create','rename','grant','bind','detach','migration_owner','retire'],
    'explorer':['schema','rows','query','list','get','put','delete','publish','replay'],
    'resources':['list','get','put','delete'],'queues':['list','publish','delete','replay'],
    'cache':['list','delete','purge'],'previews':['list','create','delete'],
    'workflows':['list','get','create','retry','cancel'],'access':['get','set'],
    'rpc':[],'playground':[],'developer':[],
}


def openapi():
    paths={}
    for feature,actions in ACTIONS.items():
        properties={'app':{'type':'string'},'id':{'type':'string'}}
        if actions:properties['action']={'type':'string','enum':actions}
        # This envelope documents dispatch, not a false promise that every feature has identical fields.
        request_schema={'type':'object','properties':properties,'additionalProperties':True}
        paths['/api/platform/'+feature]={'post':{'operationId':feature,'summary':'Hoshiko '+feature+' operations','security':[{'bearer':[]}],'requestBody':{'required':True,'content':{'application/json':{'schema':request_schema}}},'responses':{'200':{'description':'Operation result or job identifier'},'400':{'description':'Invalid operation or stale version'},'403':{'description':'Capability denied'}}}}
    paths['/api/jobs/{id}']={'get':{'operationId':'getJob','security':[{'bearer':[]}],'parameters':[{'name':'id','in':'path','required':True,'schema':{'type':'string'}},{'name':'after','in':'query','schema':{'type':'integer','minimum':0}}],'responses':{'200':{'description':'Progress, count, done, ok and result/error'}}}}
    return {'openapi':'3.1.0','info':{'title':'Hoshiko management API','version':'0.1.0'},'paths':paths,'components':{'securitySchemes':{'bearer':{'type':'http','scheme':'bearer'}}}}


def generate_client(language):
    root=resources.files('hoshiko')
    if language=='python':return root.joinpath('_client.py').read_text()
    if language=='typescript':return root.joinpath('dashboard','client.ts').read_text()
    raise ValueError('language must be python or typescript')


def binding_types(manifest):
    fields={key:'str' for key in manifest.vars}
    for collection,kind in ((manifest.databases,'Database'),(manifest.durable_objects,'ObjectNamespace'),(manifest.kv_namespaces,'KVNamespace'),(manifest.r2_buckets,'R2Bucket'),(manifest.queue_producers,'Queue'),(manifest.services,'Service'),(manifest.ratelimits,'RateLimiter'),(manifest.workflows,'WorkflowBinding')):
        for name in collection:fields[name]=kind
    if manifest.assets and manifest.assets.get("binding"):fields[manifest.assets.get("binding")]='Any'
    for name in fields:
        if not name.isidentifier() or keyword.iskeyword(name):raise ValueError('binding is not a valid Python attribute: '+name)
    text='from typing import Protocol, Any\nfrom hoshiko._bindings import Database, ObjectNamespace, KVNamespace, R2Bucket, Queue, Service, RateLimiter\nfrom hoshiko._workflows import WorkflowBinding\n\nclass TypedEnv(Protocol):\n'
    return text+(''.join('    '+name+': '+kind+'\n' for name,kind in sorted(fields.items())) or '    pass\n')


def completion(shell):
    from .cli import build_parser
    import argparse,shlex
    words=set()
    def visit(parser):
        for action in parser._actions:
            words.update(action.option_strings)
            if isinstance(action,argparse._SubParsersAction):
                for name,child in action.choices.items():words.add(name);visit(child)
    visit(build_parser());options=' '.join(sorted(words))
    if shell=='bash':return 'complete -W '+shlex.quote(options)+' hoshiko\n'
    if shell=='zsh':return '#compdef hoshiko\n_arguments '+shlex.quote('*:command:('+options+')')+'\n'
    raise ValueError('shell must be bash or zsh')


def artifact(kind,manifest=None,language='python'):
    if kind=='openapi':return {'filename':'hoshiko.openapi.json','content_type':'application/json','content':json.dumps(openapi(),indent=2)}
    if kind=='client':return {'filename':'hoshiko_client.'+('py' if language=='python' else 'ts'),'content_type':'text/plain','content':generate_client(language)}
    if kind=='bindings':
        if manifest is None:raise ValueError('bindings require a project/application')
        return {'filename':'hoshiko_env.pyi','content_type':'text/plain','content':binding_types(manifest)}
    if kind=='completion':return {'filename':'hoshiko.'+language,'content_type':'text/plain','content':completion(language)}
    raise ValueError('unknown tooling artifact')
