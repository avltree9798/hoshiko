from pathlib import Path

import pytest

from conftest import run_cli
from hoshiko.cli import management_request,ManagementClientError


def test_rpc_only_exposes_decorated_methods_and_rolls_back(servers,tmp_path):
    project=tmp_path/'app';project.mkdir()
    (project/'requirements.lock').write_text('')
    (project/'hoshi.toml').write_text('name="rpc-demo"\nentrypoint="app:fetch"\n[kura.counters]\nclass="app:Counter"\nnamespace_id="counter"\n')
    (project/'app.py').write_text('''from hoshiko import Kura,Response,rpc
async def fetch(request,env):
    return Response.json(await env.counters.get_by_name('blue').increment(1))
class Counter(Kura):
    @rpc
    def increment(self,delta):
        self.ctx.sql.execute('CREATE TABLE IF NOT EXISTS state (value INTEGER)')
        self.ctx.sql.execute('INSERT INTO state SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM state)')
        self.ctx.sql.execute('UPDATE state SET value=value+?',(delta,))
        return self.ctx.sql.execute('SELECT value FROM state').fetchone()[0]
    @rpc
    def broken(self):
        self.increment(100)
        raise ValueError('rollback')
    def private(self): return 'no'
''')
    data=tmp_path/'data';s=servers(['serve','--data-dir',str(data)]).start()
    deployed=run_cli('deploy',str(project),'--data-dir',str(data),'--no-index')
    assert deployed.returncode==0,deployed.stderr
    def call(method,args=[]): return management_request(data,{'op':'rpc_manage','app':'rpc-demo','binding':'counters','name':'blue','method':method,'args':args})
    assert call('increment',[2])['result']==2
    assert s.json('GET','/')[2]==3
    assert set(call('__describe__')['result'])=={'increment','broken'}
    for method in ('private','__dict__','broken'):
        with pytest.raises(ManagementClientError): call(method)
    assert call('increment',[0])['result']==3
