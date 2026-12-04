"""A platform, an agent, and their contract.

- Platform: its shared services and resources, what it offers every agent, never one agent's: its identity provider,
  its way in, its workers' lifecycle, its models (a default among them), its object storage (`Objects`: S3's API,
  and how an agent's credentials to it arrive), its stores (`STORES__<NAME>__<KIND>`: an S3 store's bucket in its
  object storage, a folder). Its settings are flat `NAME=value`, `__` between levels (a deploy folder's
  platform.env, ../../CONTRACT.md): read from that file (`read_platform`: values literal, every name in one of the
  contract's groups or an addition's) or, in an agent's container, from its environment.
- Agent: a folder, agents/<id>/: agent.yaml says what it is (`build.entry`, `module:name`: the framework's native
  agent or what builds it) and what it needs (`needs`: `sessions`, a `model`); agent.env, how it's deployed (its
  framework, its image, its port). Its id is its folder's name.
- contract(platform, agent): what the agent needs, checked against what the platform offers: its `Wiring`, the
  contract at runtime (its part of the sessions store, its model, its address, and its own identity to the platform's
  services: `AgentIdentity`, its `Grant`s), or `Unmet`, saying each need the platform doesn't meet. Pure: it reads no
  environment and creates nothing; what has to exist for it is deployment's (src/deployments.py).
- here(): this process's wiring: the platform from the environment, the agent from the folder AGENT__FOLDER names.
- SecretRef: where a secret is, never its value: `env:NAME`, `file:/path`, `aws-secret:<ARN>` (Secrets Manager, by
  the agent's own role); `.read()` reads it as it's needed.

What a platform guarantees (a stop reaching the run, how calls are routed, how many workers) isn't among its settings:
a later phase's, derived from what decides it.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

SCHEMES = ("env", "file", "aws-secret")  # where a secret may be
NEEDS = ("sessions", "model")  # what an agent may need, in this phase
GROUPS = {"PLATFORM", "IDENTITY", "INGRESS", "AGENTS", "LIFECYCLE", "MODELS", "OBJECTS", "STORES", "DATABASE",
          "TELEMETRY"}  # the contract's settings' groups
ADDITIONS = {"TOOLS", "SANDBOXES", "GATEWAY"}  # the deploy folders' own, beyond the contract
STORE_KINDS = {"S3": "s3", "POSTGRESQL": "postgresql", "FILE": "file"}  # a store's kind, by its URI's scheme
STORE_NAMES = ("SESSIONS", "WORKSPACES")
KEYS = "keys"  # a model access's credentials, each agent's own: its deploy names the agent's key in their place
CREDENTIALS = ("keys", "role")  # how an agent's credentials to the object storage arrive
ACTIONS = ("read", "write", "list", "delete")  # what a grant may allow in its part of a store
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class SecretRef:
    """Where a secret is: `env:NAME` (the process's environment), `file:/path` (a file the place mounts)."""
    source: str

    def __post_init__(self) -> None:
        scheme, _, where = self.source.partition(":")
        if scheme not in SCHEMES or not where:
            raise ValueError(f"a secret is {' or '.join(f'{one}:...' for one in SCHEMES)}: not {self.source!r}")

    def read(self) -> str:
        scheme, _, where = self.source.partition(":")
        if scheme == "env":
            if not os.environ.get(where):
                raise LookupError(f"the secret {self.source} isn't set")
            return os.environ[where]
        if scheme == "aws-secret":
            import boto3  # only where a secret is AWS's
            return boto3.client("secretsmanager").get_secret_value(SecretId=where)["SecretString"].strip()
        return Path(where).read_text().strip()


@dataclass(frozen=True)
class Identity:
    """The identity provider: a call's user is its token's `user_claim`, checked by the agent itself."""
    issuer: str  # the tokens' `iss`
    jwks: str  # its keys, where the agent reaches them (inside a place, maybe not the issuer's own address)
    audience: tuple[str, ...]  # a token is for one of them
    user_claim: str = "sub"


@dataclass(frozen=True)
class Ingress:
    """The way in: where an agent is reached, and what it does to calls. `kind`: "port" (each agent on a port of its
    own, at http://<host>:<its port>), "path" (one host, an agent at /<its id>), "runtime" (the place gives each
    agent its address: no host)."""
    host: str | None  # an agent's address's host; none where the place gives the address
    origins: tuple[str, ...] = ()  # browsers' origins that may call (CORS)
    refusal_status: int | None = None  # every refusal's status, its own in its body (AgentCore Runtime's 200)
    kind: str = "port"


@dataclass(frozen=True)
class Lifecycle:
    grace_s: float = 8.0  # SIGTERM to SIGKILL, less a margin: what a stopping server waits for its runs


@dataclass(frozen=True)
class ModelAccess:
    """A model provider, as the platform gives access to it: its key where it's named, `keys` where each agent has
    its own (named by the agent's deploy, in the setting's place, before it starts), none where its client finds its
    own (a role)."""
    provider: str  # "anthropic", "bedrock", ...
    credentials: SecretRef | str | None = None  # a SecretRef; KEYS, the platform's, left for each agent's deploy
    allowed: tuple[str, ...] = ()  # its models agents may use; none named, any


@dataclass(frozen=True)
class ModelChoice:
    access: str  # one of the platform's models
    id: str


@dataclass(frozen=True)
class Store:
    """Where something is kept: `file:///sessions` (a folder: `.path`), `s3://bucket/prefix` (an S3's: `.s3`, its
    endpoint and keys the agent's own AWS settings). An agent's part of a store is under its id, then the store's
    name (`<bucket>/<agent id>/sessions`): one part of a bucket per agent, whatever its stores."""
    uri: str

    @property
    def path(self) -> Path:
        """A `file://` store's folder."""
        parsed = urlparse(self.uri)
        if parsed.scheme != "file" or not parsed.path:
            raise ValueError(f"the store {self.uri} isn't a folder (file://)")
        return Path(parsed.path)

    @property
    def s3(self) -> tuple[str, str]:
        """An `s3://` store's bucket and prefix (no slash at either end; "" for the bucket's root)."""
        parsed = urlparse(self.uri)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise ValueError(f"the store {self.uri} isn't an S3 one (s3://bucket/prefix)")
        return parsed.netloc, parsed.path.strip("/")

    def part(self, name: str) -> Store:
        return Store(f"{self.uri.rstrip('/')}/{name}")


@dataclass(frozen=True)
class Objects:
    """The platform's object storage, S3's API, shared by its agents, each limited to its own parts by its identity.
    An agent reaches it by AWS's own settings (its endpoint, its region); its credentials arrive as `credentials` says:
    "keys", made for each agent and handed to its environment (the local platform's SeaweedFS); "role", its runtime's
    own, for the role it runs as, never handed over (AWS's)."""
    region: str
    credentials: str  # one of CREDENTIALS
    endpoint: str | None = None  # None: AWS's own, by its region


@dataclass(frozen=True)
class Platform:
    identity: Identity
    ingress: Ingress
    lifecycle: Lifecycle = Lifecycle()
    models: Mapping[str, ModelAccess] = field(default_factory=dict)
    default_model: ModelChoice | None = None
    objects: Objects | None = None
    stores: Mapping[str, Store] = field(default_factory=dict)  # by name: "sessions"


@dataclass(frozen=True)
class Agent:
    """An agent, as its folder says."""
    id: str
    framework: str
    entry: str  # module:name
    sessions: bool = False  # it needs its part of the platform's sessions store
    model: str | None = None  # its own, else the platform's default
    port: int | None = None  # where its place publishes it


@dataclass(frozen=True)
class Grant:
    """What an identity may do in a part of a store, and nowhere else."""
    store: Store
    actions: tuple[str, ...]  # among ACTIONS


@dataclass(frozen=True)
class AgentIdentity:
    """An agent's own identity to the platform's services: its name, what it may do (its grants), how its credentials
    arrive (the platform's objects say). Made by deployment, before the agent starts; the agent never names it: its
    credentials reach it by AWS's own settings."""
    name: str  # agent-<its id>
    grants: tuple[Grant, ...]
    credentials: str  # one of CREDENTIALS


@dataclass(frozen=True)
class Wiring:
    """An agent on its platform, the contract at runtime: what it's given, and all it reads as it starts."""
    platform: Platform
    agent: Agent
    sessions: Store | None  # its part of the platform's sessions store
    model: tuple[ModelAccess, str] | None  # its model's access, and its id
    address: str | None  # where clients reach it
    identity: AgentIdentity | None = None  # its own, where a service it uses checks one (an S3 store)


class Unmet(ValueError):
    """What an agent needs that the platform doesn't offer, each said."""

    def __init__(self, agent: str, missing: list[str]) -> None:
        super().__init__(f"{agent}: " + "; ".join(missing))
        self.missing = missing


def read_platform(path: str | Path) -> dict[str, str]:
    """A platform's settings file (platform.env, the contract's platform side): `NAME=value`, the value the rest of the
    line, literal (a `${` in one is refused: nothing is expanded); every name in one of the contract's groups or an
    addition's. A ValueError says each line that isn't."""
    said: dict[str, str] = {}
    wrong: list[str] = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, equals, value = line.partition("=")
        if not equals or not _NAME.fullmatch(name):
            wrong.append(f"line {n}: not NAME=value")
        elif name in said:
            wrong.append(f"{name}: set twice")
        elif "${" in value:
            wrong.append(f"{name}: values are literal, nothing expanded: not {value!r}")
        elif name.split("__")[0] not in GROUPS | ADDITIONS:
            wrong.append(f"{name}: not a setting of the contract's, nor an addition's")
        else:
            said[name] = value
    if wrong:
        raise ValueError(f"{path}: " + "; ".join(wrong))
    return said


def read_env(path: str | Path) -> dict[str, str]:
    """A `NAME=value` file, as compose reads one: `#` comments (inline after a space, unquoted), quotes stripped,
    `${NAME}` a name set above it. A name unset is an error, never empty."""
    said: dict[str, str] = {}
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, equals, value = (part.strip() for part in line.partition("="))
        if not equals or not _NAME.fullmatch(name):
            raise ValueError(f"{path}:{n}: not NAME=value")
        if len(value) > 1 and value[0] in "'\"" and value[-1] == value[0]:
            said[name] = value[1:-1]
        else:
            said[name] = _expanded(re.split(r"\s+#", value, maxsplit=1)[0].rstrip(), said, f"{path}:{n}")
    return said


def _expanded(value: str, said: Mapping[str, str], where: str) -> str:
    """`${NAME}` in `value`, each a name `said` has."""
    def named(found: re.Match) -> str:
        if found[1] not in said:
            raise ValueError(f"{where}: ${{{found[1]}}} isn't set above it")
        return said[found[1]]
    return re.sub(r"\$\{(\w+)\}", named, value)


def _listed(value: str) -> tuple[str, ...]:
    return tuple(one.strip() for one in value.split(",") if one.strip())


def platform(settings: Mapping[str, str]) -> Platform:
    """The platform its settings say (docker/platform.env's names); a ValueError for what's missing or wrong."""
    def needed(name: str) -> str:
        if not settings.get(name, "").strip():
            raise ValueError(f"the platform's {name} isn't set")
        return settings[name].strip()

    models, stores = {}, {}
    for name, value in settings.items():
        parts = name.split("__")
        if len(parts) == 3 and parts[0] == "MODELS" and parts[2] == "PROVIDER":
            access = parts[1]
            credentials = settings.get(f"MODELS__{access}__CREDENTIALS", "").strip()
            models[access.lower()] = ModelAccess(
                value.strip(), None if credentials in ("", "role") else KEYS if credentials == KEYS
                else SecretRef(credentials), _listed(settings.get(f"MODELS__{access}__ALLOWED", "")))
        elif parts[0] == "STORES":
            if len(parts) != 3 or parts[1] not in STORE_NAMES or parts[2] not in STORE_KINDS:
                raise ValueError(f"the platform's {name}: a store is STORES__<{'|'.join(STORE_NAMES)}>__"
                                 f"<{'|'.join(STORE_KINDS)}>")
            if parts[1].lower() in stores:
                raise ValueError(f"the platform's {parts[1]} store is given twice")
            uri = value.strip()
            if urlparse(uri).scheme != STORE_KINDS[parts[2]]:
                raise ValueError(f"the platform's {name} is a {STORE_KINDS[parts[2]]}:// URI, not {uri!r}")
            stores[parts[1].lower()] = Store(uri)
    default = None
    if settings.get("MODELS__DEFAULT__ACCESS") or settings.get("MODELS__DEFAULT__ID"):
        default = ModelChoice(needed("MODELS__DEFAULT__ACCESS").lower(), needed("MODELS__DEFAULT__ID"))
        if default.access not in models:
            raise ValueError(f"the platform's default model is {default.access}'s: it has no MODELS__"
                             f"{default.access.upper()}__PROVIDER")
        if models[default.access].allowed and default.id not in models[default.access].allowed:
            raise ValueError(f"the platform's default model, {default.id}, isn't among {default.access}'s allowed")
    objects = None
    if any(settings.get(f"OBJECTS__{one}", "").strip() for one in ("REGION", "CREDENTIALS", "ENDPOINT")):
        objects = Objects(needed("OBJECTS__REGION"), needed("OBJECTS__CREDENTIALS"),
                          settings.get("OBJECTS__ENDPOINT", "").strip() or None)
        if objects.credentials not in CREDENTIALS:
            raise ValueError(f"the platform's OBJECTS__CREDENTIALS is one of {list(CREDENTIALS)}, not "
                             f"{objects.credentials!r}")
    for name, store in stores.items():
        if store.uri.startswith("s3://") and objects is None:
            raise ValueError(f"the platform's {name} store is an S3's, and it has no object storage "
                             "(OBJECTS__REGION, OBJECTS__CREDENTIALS)")
    status = settings.get("INGRESS__REFUSAL_STATUS", "").strip()
    kind = settings.get("INGRESS__KIND", "").strip() or "port"
    if kind not in ("port", "path", "runtime"):
        raise ValueError(f"the platform's INGRESS__KIND is port, path or runtime, not {kind!r}")
    return Platform(
        identity=Identity(needed("IDENTITY__ISSUER"), needed("IDENTITY__JWKS"), _listed(needed("IDENTITY__AUDIENCE")),
                          settings.get("IDENTITY__USER_CLAIM", "").strip() or "sub"),
        ingress=Ingress(needed("INGRESS__HOST") if kind in ("port", "path") else None,
                        _listed(settings.get("INGRESS__ORIGINS", "")),
                        int(status) if status else None, kind),
        lifecycle=Lifecycle(float(settings.get("LIFECYCLE__GRACE_S", "").strip() or Lifecycle.grace_s)),
        models=models, default_model=default, objects=objects, stores=stores)


def agent(folder: str | Path) -> Agent:
    """The agent its folder says: agent.yaml (what it is, what it needs), agent.env (how it's deployed)."""
    folder = Path(folder)
    at = f"{folder.name}/agent.yaml"
    said = yaml.safe_load((folder / "agent.yaml").read_text()) or {}
    deployed = read_env(folder / "agent.env") if (folder / "agent.env").exists() else {}
    if not isinstance(said, dict) or set(said) - {"build", "needs"}:
        raise ValueError(f"{at}: build and needs, nothing else")
    build, needs = said.get("build") or {}, said.get("needs") or {}
    if not isinstance(build, dict) or set(build) - {"entry"}:
        raise ValueError(f"{at}: build is its entry, nothing else")
    entry = str(build.get("entry", ""))
    module, _, name = entry.partition(":")
    if not module or not name:
        raise ValueError(f"{at}: build.entry is module:name, not {entry!r}")
    if not isinstance(needs, dict) or set(needs) - set(NEEDS):
        raise ValueError(f"{at}: needs are among {list(NEEDS)}")
    if needs.get("model") is not None and not isinstance(needs["model"], str):
        raise ValueError(f"{at}: needs.model is a model's id")
    if not deployed.get("BUILD__FRAMEWORK"):
        raise ValueError(f"{folder.name}/agent.env: BUILD__FRAMEWORK isn't set")
    port = deployed.get("DEPLOY__PORT")
    return Agent(folder.name, deployed["BUILD__FRAMEWORK"], entry, sessions="sessions" in needs,
                 model=needs.get("model"), port=int(port) if port else None)


def contract(platform: Platform, agent: Agent) -> Wiring:
    """What `agent` needs, checked against what `platform` offers: its wiring, or Unmet saying each need unmet.

    - sessions: its part of the platform's sessions store, `<its uri>/<agent id>/sessions`.
    - model: its own (among the default access's allowed), else the platform's default; unmet if it names none and
      the platform has no default: every hosted agent calls a model, and its model is the platform's.
    - address: http://<ingress host>:<its port>, where it has a port.
    - identity: agent-<its id>, granted all of ACTIONS in its part of each bucket it uses (`<bucket>/<agent id>`,
      every store of its under it), nothing else; none where it uses no S3 store."""
    missing, sessions, model = [], None, None
    if agent.sessions:
        if "sessions" in platform.stores and not platform.stores["sessions"].uri.startswith(("s3:", "file:")):
            missing.append(f"needs sessions: its framework keeps them in a folder or an S3, and the platform's "
                           f"store is {platform.stores['sessions'].uri}")
        elif "sessions" in platform.stores:
            sessions = platform.stores["sessions"].part(f"{agent.id}/sessions")
        else:
            missing.append("needs sessions: the platform has no sessions store (STORES__SESSIONS__<KIND>)")
    default = platform.default_model
    if agent.model is not None:
        if default is None:
            missing.append(f"needs the model {agent.model}: the platform has no default model access "
                           "(MODELS__DEFAULT__ACCESS)")
        elif platform.models[default.access].allowed and agent.model not in platform.models[default.access].allowed:
            missing.append(f"needs the model {agent.model}: not among {default.access}'s allowed")
        else:
            model = (platform.models[default.access], agent.model)
    elif default is not None:
        model = (platform.models[default.access], default.id)
    else:
        missing.append("needs a model: the platform offers none (MODELS__DEFAULT__ACCESS, MODELS__DEFAULT__ID)")
    if missing:
        raise Unmet(agent.id, missing)
    ingress = platform.ingress
    address = (f"http://{ingress.host}:{agent.port}" if ingress.kind == "port" and agent.port
               else f"http://{ingress.host}/{agent.id}" if ingress.kind == "path" else None)
    used = {platform.stores[name].uri for name, part in (("sessions", sessions),) if part is not None}
    grants = tuple(Grant(Store(uri).part(agent.id), ACTIONS) for uri in sorted(used) if uri.startswith("s3://"))
    identity = AgentIdentity(f"agent-{agent.id}", grants, platform.objects.credentials) if grants else None
    return Wiring(platform, agent, sessions, model, address, identity)


def here() -> Wiring:
    """This process's agent on its platform: the platform's settings its environment's, the agent the folder
    AGENT__FOLDER names."""
    folder = os.environ.get("AGENT__FOLDER")
    if not folder:
        raise LookupError("the place names this agent's folder: AGENT__FOLDER")
    wired = contract(platform(os.environ), agent(folder))
    if wired.model and wired.model[0].credentials == KEYS:
        raise LookupError(f"{wired.agent.id}: the platform's model key is each agent's (keys): its deploy names this "
                          "agent's in MODELS__<ACCESS>__CREDENTIALS")
    return wired
