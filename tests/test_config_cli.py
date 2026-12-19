"""CLI contract for source synchronization after dashboard edits."""
import json

from conftest import copy_app, run_cli


def test_config_diff_and_safe_pull(servers,tmp_path):
    data=tmp_path/'data'; servers(['serve','--data-dir',str(data)]).start()
    project=copy_app('lab',tmp_path/'lab')
    assert run_cli('deploy',str(project),'--data-dir',str(data),'--no-index').returncode==0
    equal=run_cli('config','diff','--project',str(project),'--data-dir',str(data),'--json')
    assert equal.returncode==0, equal.stderr
    assert json.loads(equal.stdout)['equal']
    manifest=project/'hoshi.toml'; before=manifest.read_text(); manifest.write_text(before.replace('[vars]','[vars]\nCOLOR="blue"'))
    diff=run_cli('config','diff','--project',str(project),'--data-dir',str(data),'--json')
    assert diff.returncode==1 and 'vars' in diff.stdout
    refused=run_cli('config','pull','--project',str(project),'--data-dir',str(data))
    assert refused.returncode==2 and 'force' in refused.stderr
    assert 'COLOR' in manifest.read_text()
    pulled=run_cli('config','pull','--project',str(project),'--data-dir',str(data),'--force')
    assert pulled.returncode==0, pulled.stderr
    assert run_cli('config','diff','--project',str(project),'--data-dir',str(data)).returncode==0


def test_remote_config_error_is_a_clean_cli_error(tmp_path,monkeypatch,capsys):
    from argparse import Namespace
    from hoshiko import cli
    from hoshiko._remote import RemoteError
    project=copy_app('lab',tmp_path/'lab')
    def unavailable(*args):raise RemoteError('remote unavailable')
    monkeypatch.setattr(cli,'_request',unavailable)
    assert cli.cmd_config(Namespace(project=str(project),app=None,action='diff'))==2
    assert 'remote unavailable' in capsys.readouterr().err
