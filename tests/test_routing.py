"""Default app-name hosts and explicit route precedence."""
from types import SimpleNamespace

import pytest

from hoshiko._manifest import Manifest
from hoshiko._supervisor import Supervisor


def app(name, *routes):
    return SimpleNamespace(manifest=Manifest(name=name, entrypoint="app:fetch", python="3.13", routes=routes))


def route(apps, host):
    return Supervisor.route(SimpleNamespace(apps={a.manifest.name: a for a in apps},
                                            opts=SimpleNamespace(base_domain="localhost", dev_projects=[])), host)


def test_default_hosts_do_not_depend_on_deploy_order():
    alpha, beta = app("alpha"), app("beta")
    for apps in ([alpha, beta], [beta, alpha]):
        assert route(apps, "alpha.localhost") is alpha
        assert route(apps, "BETA.LOCALHOST.") is beta
        assert route(apps, "unknown.localhost") is None
        assert route(apps, None) is None


def test_explicit_routes_win_and_single_app_stays_convenient():
    alpha = app("alpha")
    exact = app("custom", "alpha.localhost")
    wildcard = app("wildcard", "*.localhost")
    fallback = app("fallback", "*")
    assert route([alpha, exact, wildcard, fallback], "alpha.localhost") is exact
    assert route([alpha, wildcard, fallback], "alpha.localhost") is wildcard
    assert route([alpha, fallback], "alpha.localhost") is alpha
    assert route([alpha, fallback], "other.test") is fallback
    assert route([alpha], "localhost") is alpha
    assert route([], "localhost") is None
    assert route([exact, fallback], "custom.localhost") is fallback


def test_public_base_domain_and_single_app_host_matching():
    alpha = app("alpha")
    server = SimpleNamespace(apps={"alpha": alpha}, opts=SimpleNamespace(base_domain="apps.example.com", dev_projects=[]))
    assert Supervisor.route(server, "alpha.apps.example.com") is alpha
    assert Supervisor.route(server, "unknown.apps.example.com") is None
    assert Supervisor.route(server, "alpha.localhost") is None


def test_env_routing_settings(tmp_path, monkeypatch):
    from hoshiko.cli import _routing_options
    from hoshiko._routing import default_url
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HOSHIKO_BASE_DOMAIN", raising=False)
    monkeypatch.delenv("HOSHIKO_PUBLIC_URL", raising=False)
    (tmp_path / ".env").write_text("HOSHIKO_BASE_DOMAIN=apps.example.com\nHOSHIKO_PUBLIC_URL=https://apps.example.com\n")
    assert _routing_options() == {"base_domain": "apps.example.com", "public_url": "https://apps.example.com"}
    assert default_url("notes", "apps.example.com", _routing_options()["public_url"], 8787) == "https://notes.apps.example.com"
    monkeypatch.setenv("HOSHIKO_BASE_DOMAIN", "localhost")
    monkeypatch.setenv("HOSHIKO_PUBLIC_URL", "http://localhost:9999")
    assert _routing_options()["base_domain"] == "localhost"
    assert default_url("notes", "localhost", _routing_options()["public_url"], 8787) == "http://notes.localhost:9999"
    assert default_url("notes", "localhost", None, 1234) == "http://notes.localhost:1234"


@pytest.mark.parametrize("domain", ["https://example.com", "*.example.com", "example.com:8787", "bad/path", "a" * 64 + ".com"])
def test_invalid_base_domains(domain):
    from hoshiko._routing import validate_base_domain
    with pytest.raises(ValueError):
        validate_base_domain(domain)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://other.com", "https://example.com/path", "https://user@example.com", "https://example.com:bad"])
def test_invalid_public_urls(url):
    from hoshiko._routing import validate_public_url
    with pytest.raises(ValueError):
        validate_public_url(url, "example.com")
