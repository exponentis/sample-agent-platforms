"""A platform, an agent and their contract (src/platforms.py): the platform's settings read as compose reads them
(`read_env`) and as the platform says them (`platform`); an agent read from its folder (`agent`); the contract's
wiring, and each need it doesn't meet (`contract`); this process's own (`here`); a secret read where it's named, never
written; the local platform and both sample agents, as the repository has them. No framework: runs in every
environment."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import platforms
from local_platform import ISSUER, placed, settings

ROOT = Path(__file__).resolve().parents[1]


def folder(tmp_path, entry: str = "shop_agent:served", needs: dict | None = None,
           env: str = "BUILD__FRAMEWORK=strands\n") -> Path:
    """An agent's folder, `shop`: its agent.yaml (`entry`, `needs`), its agent.env (`env`)."""
    agent = tmp_path / "shop"
    agent.mkdir(exist_ok=True)
    (agent / "agent.yaml").write_text(yaml.safe_dump({"build": {"entry": entry}, "needs": needs or {}}))
    (agent / "agent.env").write_text(env)
    return agent


def test_settings_are_read_as_compose_reads_them(tmp_path):
    (tmp_path / "platform.env").write_text(
        "# a comment\n\nPORT=8180\nISSUER=http://localhost:${PORT}/realm   # inline, after a space\n"
        "QUOTED='a # kept'\nHASH=a#b\n")
    assert platforms.read_env(tmp_path / "platform.env") == {
        "PORT": "8180", "ISSUER": "http://localhost:8180/realm", "QUOTED": "a # kept", "HASH": "a#b"}


@pytest.mark.parametrize("line, said", [("NAME", "not NAME=value"), ("1NAME=x", "not NAME=value"),
                                        ("NAME=${ELSEWHERE}", "isn't set above it")])
def test_a_line_that_isnt_a_setting_or_names_one_unset_is_refused(tmp_path, line, said):
    (tmp_path / "platform.env").write_text(f"{line}\n")
    with pytest.raises(ValueError, match=said):
        platforms.read_env(tmp_path / "platform.env")


def test_the_platform_is_what_its_settings_say(tmp_path):
    said = platforms.platform({**settings(tmp_path, grace_s=2), "INGRESS__ORIGINS": "https://a.test, https://b.test",
                               "MODELS__ANTHROPIC__ALLOWED": "claude-haiku-5-5,claude-sonnet-5-5"})
    assert said.identity == platforms.Identity(ISSUER, said.identity.jwks, ("shop-agents",))
    assert said.ingress == platforms.Ingress("127.0.0.1", ("https://a.test", "https://b.test"))
    assert said.lifecycle.grace_s == 2.0
    assert said.models["anthropic"] == platforms.ModelAccess(
        "anthropic", platforms.SecretRef("env:ANTHROPIC_API_KEY"), ("claude-haiku-5-5", "claude-sonnet-5-5"))
    assert said.default_model == platforms.ModelChoice("anthropic", "claude-haiku-5-5")
    assert said.stores == {"sessions": platforms.Store(tmp_path.resolve().as_uri())}


@pytest.mark.parametrize("change, said", [
    ({"IDENTITY__ISSUER": ""}, "IDENTITY__ISSUER isn't set"),
    ({"INGRESS__HOST": ""}, "INGRESS__HOST isn't set"),
    ({"MODELS__DEFAULT__ACCESS": "bedrock"}, "no MODELS__BEDROCK__PROVIDER"),
    ({"MODELS__DEFAULT__ID": ""}, "MODELS__DEFAULT__ID isn't set"),
    ({"MODELS__ANTHROPIC__ALLOWED": "claude-sonnet-5-5"}, "isn't among anthropic's allowed"),
    ({"MODELS__ANTHROPIC__CREDENTIALS": "vault:key"}, "a secret is env:... or file:..."),
])
def test_a_platform_its_settings_dont_make_is_refused(change, said):
    with pytest.raises(ValueError, match=said):
        platforms.platform({**settings(), **change})


def test_an_agent_is_what_its_folder_says(tmp_path):
    agent = folder(tmp_path, needs={"sessions": {}, "model": "claude-sonnet-5-5"},
                   env="BUILD__FRAMEWORK=openhands\nDEPLOY__PORT=8082\n")
    assert platforms.agent(agent) == platforms.Agent("shop", "openhands", "shop_agent:served", sessions=True,
                                                     model="claude-sonnet-5-5", port=8082)


@pytest.mark.parametrize("entry, needs, env, said", [
    ("shop_agent", None, "BUILD__FRAMEWORK=strands\n", "build.entry is module:name"),
    ("shop_agent:served", {"bucket": {}}, "BUILD__FRAMEWORK=strands\n", "needs are among"),
    ("shop_agent:served", {"model": 5}, "BUILD__FRAMEWORK=strands\n", "needs.model is a model's id"),
    ("shop_agent:served", None, "DEPLOY__PORT=8081\n", "BUILD__FRAMEWORK isn't set"),
])
def test_an_agent_its_folder_doesnt_make_is_refused(tmp_path, entry, needs, env, said):
    with pytest.raises(ValueError, match=said):
        platforms.agent(folder(tmp_path, entry, needs, env))


def test_the_contract_gives_an_agent_its_part_of_the_store_its_model_and_its_address(tmp_path):
    platform = platforms.platform(settings(tmp_path))
    wired = platforms.contract(platform, platforms.agent(folder(tmp_path, needs={"sessions": {}},
                                                                env="BUILD__FRAMEWORK=strands\nDEPLOY__PORT=8081\n")))
    assert wired.sessions == platforms.Store(f"{tmp_path.resolve().as_uri()}/shop/sessions")
    assert wired.sessions.path == tmp_path.resolve() / "shop" / "sessions"
    assert wired.model == (platform.models["anthropic"], "claude-haiku-5-5")  # the platform's default
    assert wired.address == "http://127.0.0.1:8081"
    assert wired.identity is None  # a folder's store checks none
    its_own = platforms.contract(platform, platforms.Agent("shop", "strands", "a:b", model="claude-sonnet-5-5"))
    assert (its_own.model[1], its_own.sessions, its_own.address) == ("claude-sonnet-5-5", None, None)


def test_on_an_s3_store_the_contract_gives_an_agent_its_own_identity_limited_to_its_part(tmp_path):
    platform = platforms.platform(settings("s3://sessions"))
    assert platform.objects == platforms.Objects("us-east-1", "keys")
    wired = platforms.contract(platform, platforms.agent(folder(tmp_path, needs={"sessions": {}})))
    assert wired.sessions == platforms.Store("s3://sessions/shop/sessions")
    assert wired.identity == platforms.AgentIdentity(
        "agent-shop", (platforms.Grant(platforms.Store("s3://sessions/shop"), ("read", "write", "list", "delete")),),
        "keys")
    assert platforms.contract(platform, platforms.Agent("shop", "strands", "a:b")).identity is None  # uses no S3


@pytest.mark.parametrize("change, said", [
    ({"OBJECTS__REGION": "", "OBJECTS__CREDENTIALS": ""}, "the platform's sessions store is an S3's, and it has no"),
    ({"OBJECTS__CREDENTIALS": "token"}, "OBJECTS__CREDENTIALS is one of"),
    ({"OBJECTS__REGION": ""}, "OBJECTS__REGION isn't set"),
])
def test_an_s3_store_without_object_storage_or_with_credentials_it_cant_hand_is_refused(change, said):
    with pytest.raises(ValueError, match=said):
        platforms.platform({**settings("s3://sessions"), **change})


def test_the_contract_says_each_need_the_platform_doesnt_meet():
    platform = platforms.platform({**settings(), "MODELS__ANTHROPIC__ALLOWED": "claude-haiku-5-5"})
    with pytest.raises(platforms.Unmet) as unmet:
        platforms.contract(platform, platforms.Agent("shop", "strands", "a:b", sessions=True,
                                                     model="claude-sonnet-5-5"))
    assert unmet.value.missing == ["needs sessions: the platform has no sessions store (STORES__SESSIONS__<KIND>)",
                                   "needs the model claude-sonnet-5-5: not among anthropic's allowed"]
    bare = {name: value for name, value in settings().items() if not name.startswith("MODELS__DEFAULT__")}
    with pytest.raises(platforms.Unmet, match="needs a model: the platform offers none"):
        platforms.contract(platforms.platform(bare), platforms.Agent("shop", "strands", "a:b"))
    with pytest.raises(platforms.Unmet, match="no default model access"):
        platforms.contract(platforms.platform(bare), platforms.Agent("shop", "strands", "a:b", model="x"))


def test_here_is_this_processs_agent_wired_to_its_platform(tmp_path, monkeypatch):
    for name, value in placed(tmp_path, "strands", "served_scripted:strands").items():
        monkeypatch.setenv(name, value)
    wired = platforms.here()
    assert (wired.agent.id, wired.agent.framework) == ("shop", "strands")
    assert wired.sessions.path == tmp_path.resolve() / "shop" / "sessions"
    monkeypatch.delenv("AGENT__FOLDER")
    with pytest.raises(LookupError, match="AGENT__FOLDER"):
        platforms.here()


def test_a_secret_is_read_where_its_named_as_its_needed(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_SECRET", "s3cret")
    (tmp_path / "key").write_text("from-a-file\n")
    assert platforms.SecretRef("env:SHOP_SECRET").read() == "s3cret"
    assert platforms.SecretRef(f"file:{tmp_path / 'key'}").read() == "from-a-file"
    monkeypatch.delenv("SHOP_SECRET")
    with pytest.raises(LookupError, match="isn't set"):
        platforms.SecretRef("env:SHOP_SECRET").read()


def test_a_store_thats_not_a_folder_has_no_path():
    with pytest.raises(ValueError, match="isn't a folder"):
        _ = platforms.Store("s3://bucket/sessions").path


LOCAL = """PLATFORM__NAME=deploy
PLATFORM__NETWORK=deploy_default
IDENTITY__ISSUER=http://identity.localhost:8181/realms/deploy
IDENTITY__JWKS=http://identity.localhost:8181/realms/deploy/protocol/openid-connect/certs
IDENTITY__AUDIENCE=deploy-agents
IDENTITY__USER_CLAIM=sub
INGRESS__KIND=port
INGRESS__HOST=127.0.0.1
INGRESS__ORIGINS=http://localhost:8765
AGENTS__PORT=8080
LIFECYCLE__GRACE_S=8
OBJECTS__ENDPOINT=http://objects.localhost:8334
OBJECTS__REGION=us-east-1
OBJECTS__CREDENTIALS=keys
STORES__SESSIONS__S3=s3://agents
STORES__WORKSPACES__S3=s3://agents
MODELS__ANTHROPIC__PROVIDER=anthropic
MODELS__ANTHROPIC__CREDENTIALS=keys
MODELS__ANTHROPIC__ALLOWED=claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5
MODELS__DEFAULT__ACCESS=anthropic
MODELS__DEFAULT__ID=claude-haiku-5-5
DATABASE__ENDPOINT=postgresql://postgres:5432
DATABASE__CREDENTIALS=keys
TOOLS__STOCK__URL=http://stock:8001/mcp
SANDBOXES__URL=http://sandbox:8080
"""  # as deploy-local's bin/up.sh writes it (fewer additions), its values a run's


def test_the_deploy_folders_settings_meet_the_sample_agents_needs(tmp_path):
    (tmp_path / "local.env").write_text(LOCAL)
    agentcore = LOCAL.replace("INGRESS__KIND=port\nINGRESS__HOST=127.0.0.1\n", "INGRESS__KIND=runtime\n").replace(
        "OBJECTS__ENDPOINT=http://objects.localhost:8334\n", "").replace("OBJECTS__CREDENTIALS=keys",
                                                                    "OBJECTS__CREDENTIALS=role")
    (tmp_path / "agentcore.env").write_text(agentcore)
    shop = platforms.agent(ROOT.parent / "agents" / "strands-shop")
    local = platforms.contract(platforms.platform(platforms.read_platform(tmp_path / "local.env")), shop)
    assert (local.sessions.uri, local.model[0].credentials, local.model[1], local.address) == (
        "s3://agents/strands-shop/sessions", platforms.KEYS, "claude-haiku-5-5", "http://127.0.0.1:8091")
    assert local.identity == platforms.AgentIdentity(
        "agent-strands-shop", (platforms.Grant(platforms.Store("s3://agents/strands-shop"), platforms.ACTIONS),),
        "keys")
    on_agentcore = platforms.contract(platforms.platform(platforms.read_platform(tmp_path / "agentcore.env")),
                                      shop)
    assert (on_agentcore.address, on_agentcore.identity.credentials) == (None, "role")


def test_a_platforms_file_is_read_literally_and_by_the_contracts_names(tmp_path):
    (tmp_path / "platform.env").write_text(LOCAL + "COLOR__MAIN=blue\nIDENTITY__AUDIENCE=again\n"
                                           "TELEMETRY__ENDPOINT=${OBJECTS__ENDPOINT}\n")
    with pytest.raises(ValueError) as wrong:
        platforms.read_platform(tmp_path / "platform.env")
    assert all(said in str(wrong.value) for said in ("COLOR__MAIN: not a setting", "IDENTITY__AUDIENCE: set twice",
                                                      "TELEMETRY__ENDPOINT: values are literal"))


def test_an_s3_store_is_its_bucket_and_prefix_and_its_part_is_under_it():
    assert platforms.Store("s3://sessions").part("shop").s3 == ("sessions", "shop")
    assert platforms.Store("s3://sessions/tests/").s3 == ("sessions", "tests")
    with pytest.raises(ValueError, match="isn't an S3 one"):
        _ = platforms.Store("file:///sessions").s3
