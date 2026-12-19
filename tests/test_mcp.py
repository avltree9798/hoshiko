"""A real stdio session and strict tool boundaries, before implementation."""
import json
import pytest
from conftest import run_cli


def test_mcp_stdio_initialize_discover_docs_and_shutdown():
    messages=[dict(jsonrpc='2.0',id=1,method='initialize',params=dict(protocolVersion='2025-11-25',capabilities={},clientInfo={'name':'qa','version':'1'})),
              dict(jsonrpc='2.0',method='notifications/initialized'),dict(jsonrpc='2.0',id=2,method='tools/list'),
              dict(jsonrpc='2.0',id=3,method='tools/call',params={'name':'read_docs','arguments':{'page':'releases'}})]
    result=run_cli('mcp','--data-dir','/nonexistent-test-server',input=''.join(json.dumps(m)+'\n' for m in messages))
    assert result.returncode==0,result.stderr
    replies=[json.loads(line) for line in result.stdout.splitlines()]
    assert replies[0]['result']['protocolVersion']=='2025-11-25'
    tools=replies[1]['result']['tools']
    assert {'list_apps','read_docs','list_releases','get_release','list_resources','get_resource_schema','get_job'} <= {tool['name'] for tool in tools}
    assert not any(tool['name']=='promote_release' for tool in tools)
    assert 'Release Manager' in replies[2]['result']['content'][0]['text']


def test_mcp_tool_arguments_cannot_override_authorization_or_readonly_mode():
    from hoshiko._mcp import MCPServer
    calls=[];server=MCPServer(lambda fields:calls.append(fields) or {})
    def request(name,args):return server.handle({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}})
    server.handle({'jsonrpc':'2.0','id':0,'method':'initialize','params':{'protocolVersion':'2025-11-25'}})
    server.handle({'jsonrpc':'2.0','method':'notifications/initialized'})
    for fields in ({'app':'shop','_principal':'owner:root'},{'app':'shop','op':'secret_list'}):
        assert request('list_releases',fields)['error']['code']==-32602
    assert request('promote_release',{'app':'shop','id':'fake','expected_version':1})['error']['code']==-32602
    assert calls==[]


def test_mcp_remote_uses_scoped_server_permissions(servers,tmp_path):
    from hoshiko.cli import management_request
    from hoshiko._mcp import MCPServer
    from hoshiko._remote import Remote
    data=tmp_path/'data';running=servers(['serve','--data-dir',str(data),'--admin','127.0.0.1:0']).start()
    token=management_request(data,{'op':'token_create','name':'mcp-reader','policy':{'*':['read']}})['token']
    server=MCPServer(Remote(running.admin_url,token).request,allow_writes=True)
    server.handle({'jsonrpc':'2.0','id':0,'method':'initialize','params':{'protocolVersion':'2025-11-25'}})
    server.handle({'jsonrpc':'2.0','method':'notifications/initialized'})
    reply=server.handle({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'create_release','arguments':{'app':'shop','name':'v1'}}})
    assert reply['result']['isError'] and 'permission denied' in reply['result']['content'][0]['text']
    assert token not in json.dumps(reply)


def test_mcp_rejects_batches_bad_json_and_premature_calls():
    result=run_cli('mcp',input='not json\n[]\n'+json.dumps({'jsonrpc':'2.0','id':3,'method':'tools/list'})+'\n')
    replies=[json.loads(line) for line in result.stdout.splitlines()]
    assert [r['error']['code'] for r in replies]==[-32700,-32600,-32002]
