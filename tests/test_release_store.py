import sqlite3
import pytest
from hoshiko._releases import ReleaseStore,validate_checks


def test_release_metadata_idempotency_and_durable_audit(tmp_path):
    conn=sqlite3.connect(tmp_path/'control.sqlite3',autocommit=True)
    store=ReleaseStore(conn)
    fields=dict(name='v1.4.0',notes='Ready for review',commit='a'*40,checks=[{'path':'/health','status':200}],request_key='intent-one')
    first=store.create('alpha',1,fields,'user:one')
    again=store.create('alpha',1,fields,'user:one')
    assert first['id']==again['id'] and first['status']=='draft'
    with pytest.raises(ValueError,match='reused'):store.create('alpha',1,dict(fields,notes='different'),'user:one')
    store.transition(first['id'],'building','user:one',version=2)
    conn.close();conn=sqlite3.connect(tmp_path/'control.sqlite3',autocommit=True);store=ReleaseStore(conn)
    recovered=store.get('alpha',first['id'])
    assert recovered['status']=='failed' and 'interrupted' in recovered['error']
    assert [event['state'] for event in recovered['events']]==['draft','building','failed']
    conn.close()


@pytest.mark.parametrize('checks',[[{'path':'https://example.com','status':200}],[{'path':'//example.com','status':200}],[{'path':'/\r\nHost: example.com','status':200}],[{'path':'/health#secret','status':200}],[{'path':'/health','status':True}],[]])
def test_release_checks_reject_external_or_invalid_targets(checks):
    with pytest.raises(ValueError):validate_checks(checks)


def test_artifact_identity_covers_static_assets_and_rejects_links(tmp_path):
    from hoshiko._releases import artifact_digest
    (tmp_path/'app.py').write_text('pass\n');(tmp_path/'index.html').write_text('first')
    before=artifact_digest(tmp_path)
    (tmp_path/'index.html').write_text('second')
    assert artifact_digest(tmp_path)!=before
    (tmp_path/'outside-link').symlink_to('/etc/hosts')
    with pytest.raises(ValueError,match='symbolic'):artifact_digest(tmp_path)
