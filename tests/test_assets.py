import asyncio
from pathlib import Path

from hoshiko import Request
from hoshiko._assets import AssetBinding
from hoshiko._manifest import _validate


def test_assets_head_etag_spa_and_path_safety(tmp_path):
    public=tmp_path/'public';public.mkdir();(public/'index.html').write_text('<h1>app</h1>');(public/'app.js').write_text('hello')
    outside=tmp_path/'secret';outside.write_text('private');(public/'leak').symlink_to(outside)
    binding=AssetBinding(tmp_path,{'directory':'public','not_found_handling':'spa'})
    def fetch(path,**kwargs): return asyncio.run(binding.fetch(Request('http://app'+path,**kwargs)))
    response=fetch('/app.js'); assert response.status==200 and response.headers.get('content-type').startswith('text/javascript')
    assert fetch('/app.js',method='HEAD').body==b''
    assert fetch('/app.js',headers={'if-none-match':response.headers.get('etag')}).status==304
    assert fetch('/deep/link').body==b'<h1>app</h1>'
    for path in ('/../secret','/%2e%2e/secret','/.env','/leak'):
        assert fetch(path).status==404
    manifest=_validate({'name':'app','entrypoint':'app:fetch','assets':{'directory':'public','binding':'ASSETS','not_found_handling':'spa'}},source='test')
    assert manifest.assets['binding']=='ASSETS' and 'ASSETS' in manifest.binding_names()
    assert _validate(manifest.to_dict(),source='roundtrip')==manifest


def test_assets_routing_and_binding_in_a_real_worker(servers,tmp_path):
    from conftest import run_cli
    project=tmp_path/'site';project.mkdir();(project/'public').mkdir()
    (project/'public'/'index.html').write_text('static index')
    (project/'public'/'file.txt').write_text('asset file')
    (project/'requirements.lock').write_text('')
    (project/'hoshi.toml').write_text('name="asset-demo"\nentrypoint="app:fetch"\n[assets]\ndirectory="public"\nbinding="ASSETS"\n')
    (project/'app.py').write_text('''from hoshiko import Response,Request
async def fetch(request,env):
    if request.path=='/binding': return await env.ASSETS.fetch(Request('http://app/file.txt'))
    return Response.text('worker',status=404 if request.path=='/file.txt' else 200)
''')
    data=tmp_path/'data';server=servers(['serve','--data-dir',str(data)]).start()
    assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    assert server.request('GET','/')[2]==b'static index'
    assert server.request('GET','/binding')[2]==b'asset file'
    manifest=project/'hoshi.toml';manifest.write_text(manifest.read_text()+'worker_first=true\n')
    assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    assert server.request('GET','/')[2]==b'worker'
    assert server.request('GET','/file.txt')[2]==b'asset file'


def test_assets_directory_rejects_symlinked_ancestors(tmp_path):
    import pytest
    source=tmp_path/'source';source.mkdir()
    outside=tmp_path/'outside';(outside/'nested').mkdir(parents=True)
    (outside/'nested'/'secret').write_text('private')
    (source/'link').symlink_to(outside,target_is_directory=True)
    with pytest.raises(ValueError,match='inside the project'):
        AssetBinding(source,{'directory':'link/nested'})
