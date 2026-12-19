from conftest import copy_app,run_cli,wait_for
from hoshiko.cli import management_request


def test_preview_has_isolated_bindings_no_secrets_and_independent_url(servers,tmp_path):
    data=tmp_path/'data';s=servers(['serve','--data-dir',str(data)]).start()
    project=copy_app('features',tmp_path/'features')
    assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    def call(op,**fields): return management_request(data,{'op':op,'app':'features',**fields})
    call('secret_put',name='API_KEY',value='production-secret')
    s.request('PUT','/kv/user',body=b'alice',headers={'host':'features.test'})
    created=call('preview_manage',action='create',name='review',version=1)
    def done():
        job=call('job_poll',id=created['job'])
        return job if job['done'] else None
    result=wait_for(done,timeout=60);assert result['ok'],result
    preview=call('preview_manage',action='list')['items'][0]
    assert preview['app']=='features--review'
    assert preview['url'].startswith('http://features--review.localhost:')
    assert s.json('GET','/kv/user',headers={'host':'features--review.localhost'})[2]['value'] is None
    assert s.json('GET','/secret',headers={'host':'features--review.localhost'})[2]['API_KEY'] is None
    s.request('PUT','/kv/user',body=b'bob',headers={'host':'features--review.localhost'})
    assert s.json('GET','/kv/user',headers={'host':'features.test'})[2]['value']=='alice'
    call('preview_manage',action='delete',name='review')
    assert call('preview_manage',action='list')['items']==[]
    # A removed preview can be recreated, reattaching its retained isolated data.
    created=call('preview_manage',action='create',name='review',version=1)
    result=wait_for(done,timeout=60);assert result['ok'],result
    assert s.json('GET','/kv/user',headers={'host':'features--review.localhost'})[2]['value']=='bob'
