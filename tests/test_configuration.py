"""Structured configuration export, validated deployment, and editor isolation."""
import json
import tomllib

import pytest

from conftest import APPS, EXAMPLES, copy_app, run_cli, wait_for
from hoshiko._configuration import manifest_toml, validate_configuration
from hoshiko._manifest import ManifestError, _validate, load_manifest
from hoshiko.cli import ManagementClientError, management_request


@pytest.mark.parametrize("project", [APPS / "features", APPS / "lab", EXAMPLES / "counter", EXAMPLES / "notes"])
def test_export_round_trip(project):
    manifest = load_manifest(project)
    assert _validate(tomllib.loads(manifest_toml(manifest)), source="export") == manifest


def test_export_unicode_and_escaping():
    manifest = _validate({"name":"app", "entrypoint":"app:fetch", "vars":{"TEXT":"星子 😀\n\"\\\t"}}, source="test")
    assert _validate(tomllib.loads(manifest_toml(manifest)), source="export") == manifest
    with pytest.raises(ManifestError):
        validate_configuration({**manifest.to_dict(), "name":"renamed"}, "app")
    with pytest.raises(ManifestError):
        validate_configuration({**manifest.to_dict(), "ratelimits":[{"binding":7}]}, "app")


def test_configuration_deploy_keeps_code_edits_and_exports_active_only(servers, tmp_path):
    data = tmp_path / "data"
    s = servers(["serve", "--data-dir", str(data)]).start()
    project = copy_app("lab", tmp_path / "lab")
    assert run_cli("deploy", str(project), "--data-dir", str(data), "--no-index").returncode == 0
    def call(op, **args):
        return management_request(data, {"op":op, "app":"lab", **args})
    call("secret_put", name="TOKEN", value="never-in-the-export")
    call("workspace_info")
    call("workspace_write", path="impl.py", content='IMPL = "pending"\n')
    snapshot = call("configuration_get")
    assert "never-in-the-export" not in json.dumps(snapshot)
    config = snapshot["configuration"]
    config["vars"]["GREETING"] = "dashboard"
    job = call("configuration_deploy", version=snapshot["version"], configuration=config)["job"]
    def done():
        result = call("job_poll", id=job)
        return result if result["done"] else None
    result = wait_for(done, timeout=60)
    assert result["ok"], result
    current = call("configuration_get")
    assert current["configuration"]["vars"]["GREETING"] == "dashboard"
    assert tomllib.loads(current["toml"])["vars"]["GREETING"] == "dashboard"
    assert s.json("GET", "/impl")[2]["impl"] == "v1"
    metrics = call("metrics_get", window="1h")
    assert metrics["requests"] >= 1 and metrics["statuses"]["200"] >= 1
    assert metrics["p99_ms"] is not None
    assert call("workspace_read", path="impl.py")["content"] == 'IMPL = "pending"\n'
    ws = call("workspace_info")
    assert ws["base_version"] == ws["active_version"] == current["version"]
    with pytest.raises(ManagementClientError, match="changed"):
        call("configuration_deploy", version=snapshot["version"], configuration=config)
    bad = {**current["configuration"], "vars":{"TOKEN":"plain"}}
    with pytest.raises(ManagementClientError, match="stored secret"):
        call("configuration_deploy", version=current["version"], configuration=bad)
    # Invalid application code fails activation without replacing the current config.
    bad = {**current["configuration"], "entrypoint":"missing:handler"}
    job = call("configuration_deploy", version=current["version"], configuration=bad)["job"]
    result = wait_for(done, timeout=60)
    assert not result["ok"]
    assert call("configuration_get")["version"] == current["version"]
