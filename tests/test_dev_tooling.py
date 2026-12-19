import ast
import json
import pytest
from conftest import run_cli


def test_binding_types_follow_manifest_without_embedding_values(tmp_path):
    from hoshiko._tooling import binding_types
    from hoshiko._manifest import load_manifest
    (tmp_path/'hoshi.toml').write_text('name="typed-app"\nentrypoint="app:fetch"\n[vars]\nBRAND="private-configuration-value"\n[databases.DB]\ndatabase_id="ledger"\n[[stores]]\nbinding="STATE"\nid="state"\n')
    output=binding_types(load_manifest(tmp_path))
    ast.parse(output)
    assert 'DB: Database' in output and 'STATE: KVNamespace' in output and 'BRAND: str' in output
    assert 'private-configuration-value' not in output and 'ledger' not in output


def test_generated_clients_and_openapi_are_valid_and_cover_release_lifecycle():
    from hoshiko._tooling import generate_client,openapi
    code=generate_client('python');ast.parse(code)
    api=openapi()
    assert api['openapi']=='3.1.0'
    assert '/api/platform/releases' in api['paths'] and '/api/jobs/{id}' in api['paths']
    assert {'build','verify','promote','rollback'}<=set(api['paths']['/api/platform/releases']['post']['requestBody']['content']['application/json']['schema']['properties']['action']['enum'])
    assert 'HOSHIKO_TOKEN' in code and 'Authorization' in code
    ts=generate_client('typescript');assert 'export class HoshikoClient' in ts and 'expected_version' in ts
    with pytest.raises(ValueError):generate_client('shell-with-credentials')


def test_tooling_cli_writes_requested_artifact(tmp_path):
    target=tmp_path/'client.py'
    result=run_cli('tooling','client','--language','python','--output',str(target))
    assert result.returncode==0,result.stderr
    ast.parse(target.read_text())
    # Generated artifacts must not silently overwrite local source.
    result=run_cli('tooling','client','--language','python','--output',str(target))
    assert result.returncode!=0


def test_developer_api_requires_app_read_and_can_download_contracts(servers,tmp_path):
    from hoshiko.cli import management_request as request,ManagementClientError
    data=tmp_path/'data';servers(['serve','--data-dir',str(data)]).start()
    app=tmp_path/'app';app.mkdir();(app/'hoshi.toml').write_text('name="tooling-demo"\nentrypoint="app:fetch"\n')
    (app/'requirements.lock').write_text('');(app/'app.py').write_text('from hoshiko import Response\nasync def fetch(request,env):return Response.text("ok")\n')
    assert run_cli('deploy',str(app),'--data-dir',str(data),'--no-index').returncode==0
    reply=request(data,{'op':'developer_manage','app':'tooling-demo','feature':'tooling','action':'generate','kind':'openapi','_principal':'user:reader'})
    assert json.loads(reply['content'])['paths']['/api/platform/releases']
    request(data,{'op':'access_manage','action':'set','principal':'user:outsider','policy':{}})
    with pytest.raises(ManagementClientError,match='permission denied'):
        request(data,{'op':'developer_manage','app':'tooling-demo','feature':'tooling','action':'generate','kind':'openapi','_principal':'user:outsider'})


def test_standalone_client_calls_authenticated_api_and_rejects_unsafe_urls(servers,tmp_path):
    from hoshiko._client import HoshikoClient,ClientError
    from hoshiko.cli import management_request as request
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data),'--admin','127.0.0.1:0']).start()
    token=request(data,dict(op='token_create',name='generated-client',policy={'*':['read']}))['token']
    client=HoshikoClient(server.admin_url,token)
    assert client.call('catalog',{'action':'list'})['items']==[]
    with pytest.raises(ClientError):client.create_release('forbidden','v1')
    for url in ('http://remote.example.test','https://token:secret@example.test','https://example.test/#fragment'):
        with pytest.raises(ValueError):HoshikoClient(url,token)
