"""Documentation ships within Hoshiko, without deploying an extra application."""
import json
from importlib import resources

from test_console import Browser


def test_platform_documentation_covers_features_and_is_served_without_an_app(servers,tmp_path):
    root=resources.files('hoshiko').joinpath('dashboard','docs')
    pages=json.loads(root.joinpath('pages.js').read_text().removeprefix('window.DOC_PAGES = ').removesuffix(';\n'))
    required={'mcp','git-ci','test-environments','snapshots','traces','errors','tooling','environments','architecture','developer-guide','code','explorers','playground','logs','docker','troubleshooting','releases','resources','overview','quickstart','runtime','assets','variables','database','kura','rpc','alarms','stores','buckets','queues','workflows','services','cache','ratelimits','scheduled','websockets','streaming','deployments','previews','access','metrics','configuration','api','backups','showcase'}
    assert required <= {page['id'] for page in pages}
    assert all(page['title'] and page['description'] and page['sections'] for page in pages)
    server=servers(['serve','--data-dir',str(tmp_path/'data'),'--admin','127.0.0.1:0']).start()
    browser=Browser(server.admin_url)
    status,headers,_=browser.request('GET','/docs')
    assert status==302 and headers['location']=='/docs/'
    for path in ('/docs/','/docs/app.js','/docs/pages.js','/docs/style.css'):
        status,headers,body=browser.request('GET',path)
        assert status==200 and body,path
        assert 'content-security-policy' in headers
    assert browser.request('HEAD','/docs/')[0]==200
    assert browser.request('GET','/docs/../../pyproject.toml')[0]==404
    assert 'Hoshiko' in browser.request('GET','/docs/')[2]


def test_documentation_navigation_and_generated_content_are_consistent():
    import runpy
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    authored=runpy.run_path(str(root/'scripts/build_docs.py'))['PAGES']
    shipped=json.loads((root/'src/hoshiko/dashboard/docs/pages.js').read_text().removeprefix('window.DOC_PAGES = ').removesuffix(';\n'))
    assert shipped==authored, 'regenerate the shipped documentation after editing its source'
    ids=[page['id'] for page in shipped]
    assert len(ids)==len(set(ids))
    for page in shipped:
        for section in page['sections']:
            assert set(section.get('cards') or [])<=set(ids), (page['id'],section['title'])
            table=section.get('table')
            if table:assert all(len(row)==len(table['headers']) for row in table['rows'])
            if section.get('language')=='json' and section.get('code'):json.loads(section['code'])
