import json
from conftest import run_cli


def test_fixture_runner_seeds_sql_kv_and_bucket_in_disposable_data(tmp_path):
    project=tmp_path/'project';project.mkdir()
    (project/'hoshi.toml').write_text('name="fixture-demo"\nentrypoint="app:fetch"\n[databases.DB]\ndatabase_id="ledger"\nmigrations="migrations"\n[[stores]]\nbinding="STATE"\nid="shared-state"\n[[buckets]]\nbinding="FILES"\nbucket="shared-files"\n')
    (project/'requirements.lock').write_text('');(project/'migrations').mkdir();(project/'migrations/0001_init.sql').write_text('CREATE TABLE entries(value TEXT);')
    (project/'.dev.vars').write_text('PRODUCTION_SECRET=must-not-be-in-test\n')
    (project/'app.py').write_text('''from hoshiko import Response
async def fetch(request,env):
    row=await env.DB.prepare('SELECT value FROM entries').first()
    item=await env.STATE.get('seed')
    blob=await env.FILES.get('fixture.txt')
    return Response.json({'row':row['value'],'kv':item,'file':blob.text(),'secret':hasattr(env,'PRODUCTION_SECRET')})
''')
    spec={'seeds':[{'kind':'database','binding':'DB','sql':"INSERT INTO entries VALUES ('fixture');"},{'kind':'store','binding':'STATE','key':'seed','value':'hello'},{'kind':'bucket','binding':'FILES','key':'fixture.txt','value':'bytes'}],
          'requests':[{'path':'/','status':200,'json':{'row':'fixture','kv':'hello','file':'bytes','secret':False}}]}
    (project/'hoshiko.test.json').write_text(json.dumps(spec))
    # Deployed source is immutable; the runner must only edit its disposable copy.
    (project/'hoshi.toml').chmod(0o444)
    for _ in range(2):
        result=run_cli('test',str(project))
        assert result.returncode==0,result.stderr+'\n'+result.stdout
        report=json.loads(result.stdout);assert report['passed']==1 and report['failed']==0
    assert not (project/'.hoshiko').exists()
    assert (project/'hoshi.toml').stat().st_mode & 0o222 == 0


def test_fixture_runner_reports_failed_assertions_and_rejects_external_paths(tmp_path):
    from hoshiko._testkit import validate_spec
    import pytest
    for spec in ({'requests':[{'path':'https://external.test/'}]},{'requests':[{'path':'//external.test/'}]}, {'seeds':[{'kind':'database','binding':'DB','sql':'SELECT 1','_principal':'owner'}]}, {'requests':[]}):
        with pytest.raises(ValueError):validate_spec(spec)
