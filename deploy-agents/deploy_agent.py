"""An agent hosted on a platform: `platform.host(agent)`. The platform is two things: what's built once and shared
(a deploy folder's bin/up.sh makes it; its platform.env says where it is, ../CONTRACT.md), and what's made for each
agent as it's hosted. An agent on a platform is a deploy folder of its own, in the deploy folders' shape, so deploy-ui
runs it as it runs any (bin/up.sh, check.sh, status.sh, removes.sh, down.sh; deploy.env; README.md):
deploy-agents/deploy-<agent>-<platform>/, its deploy.env naming the agent and the platform's folder.

    python3 deploy-agents/deploy_agent.py new deploy-local strands-shop    # deploy-agents/deploy-strands-shop-local/
    python3 deploy-agents/deploy_agent.py wire deploy-agents/deploy-strands-shop-local [--plan]

`new` writes the folder (its scripts the same in every agent's folder: each a step of ../agent.sh). `wire`, run by
its bin/up.sh and check.sh each time, reads the platform's settings as they are then and the agent's folder, matches
them by the contract (agent-server/common/platforms.py: the agent's wiring, or every need unmet, each said), and
writes what its steps read into its out/: wiring.env (its values, the place among them) and agent.env (its
container's environment, no secret in it); `--plan` says the wiring, writing nothing.

The place is the platform's way in (INGRESS__KIND): `port`, this machine (deploy-local); `runtime`, AgentCore
(deploy-agentcore); `path`, EKS (deploy-eks). A model access whose key is each agent's (`keys`) gets the agent's
own named in its place: `env:<PROVIDER>_API_KEY` locally (the key in the agent's secrets file), `aws-secret:<ARN>`
on AWS (its secret, made for it).
"""
from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent  # deploy-agents/
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "agent-server" / "common"))
import platforms  # noqa: E402

PLACES = {"port": "local", "runtime": "agentcore", "path": "eks"}  # by the platform's way in



def wired(folder: Path, agent: str) -> tuple[dict[str, str], platforms.Wiring]:
    """The platform's settings, and the agent wired to it; SystemExit saying what's missing or unmet."""
    settings_file = folder / "platform.env"
    if not settings_file.exists():
        raise SystemExit(f"No {settings_file}: the platform isn't up ({folder.name}/bin/up.sh writes it)")
    if not (ROOT / "agents" / agent / "agent.yaml").exists():
        raise SystemExit(f"No agent {agent!r}: agents/<agent>/agent.yaml")
    settings = platforms.read_platform(settings_file)
    try:
        return settings, platforms.contract(platforms.platform(settings), platforms.agent(ROOT / "agents" / agent))
    except platforms.Unmet as unmet:
        raise SystemExit(f"{folder.name} doesn't meet {agent}'s needs:\n  " + "\n  ".join(unmet.missing)) from None


def environment(settings: dict[str, str], wiring: platforms.Wiring, keys: dict[str, str | None]) -> list[str]:
    """The agent's container's environment: the platform's settings as they are, but a model access's `keys` named
    as `keys` says (the agent's own; left out where its stack names it, None); what AWS's own clients read for the
    platform's object storage; then the agent's own settings, its agent.env but its image's and its deploy's
    (BUILD__, DEPLOY__): its framework's, say, as OpenHands' banner off. A platform's setting it names: an error."""
    lines = [f"{name}={keys.get(name, value)}" for name, value in settings.items() if keys.get(name, "") is not None]
    objects = wiring.platform.objects
    if objects is not None:
        # Both names: botocore (boto3) reads AWS_DEFAULT_REGION alone, other SDKs AWS_REGION.
        lines += [f"AWS_REGION={objects.region}", f"AWS_DEFAULT_REGION={objects.region}"] + (
            [f"AWS_ENDPOINT_URL_S3={objects.endpoint}"] if objects.endpoint else [])
    given = {name.partition("=")[0] for name in lines}
    own = platforms.read_env(ROOT / "agents" / wiring.agent.id / "agent.env")
    for name, value in own.items():
        if name.startswith(("BUILD__", "DEPLOY__")):
            continue
        if name in given:
            raise SystemExit(f"agents/{wiring.agent.id}/agent.env names {name}, the platform's")
        lines.append(f"{name}={value}")
    return lines


def model_keys(settings: dict[str, str], wiring: platforms.Wiring, place: str) -> dict[str, str | None]:
    """For each model access whose key is each agent's: the setting, and where this agent's key is named. On
    AWS, None: its stack names its secret's ARN there as it makes it (places/<place>/main.tf)."""
    keys = {}
    for name, value in settings.items():
        if name.startswith("MODELS__") and name.endswith("__CREDENTIALS") and value == platforms.KEYS:
            provider = settings[name.removesuffix("__CREDENTIALS") + "__PROVIDER"].upper()
            keys[name] = f"env:{provider}_API_KEY" if place == "local" else None
    if wiring.model and wiring.model[0].credentials == platforms.KEYS and not keys:
        raise SystemExit("the agent's model's key is each agent's, and no setting says which access")
    return keys


def values(folder: Path, settings: dict[str, str], wiring: platforms.Wiring, place: str,
           keys: dict[str, str | None]) -> dict[str, str]:
    """The agent's deploy.env: what its place's steps need, from the platform's settings and the wiring."""
    agent, platform = wiring.agent, wiring.platform
    said = {"AGENT": agent.id, "FRAMEWORK": agent.framework, "PLATFORM_FOLDER": str(folder.resolve()),
            "PLATFORM": settings["PLATFORM__NAME"], "DEPLOY_AGENTS": str(HERE),
            "IDENTITY": wiring.identity.name if wiring.identity else "",
            "GRANTS": " ".join(f"{one.store.s3[0]}/{one.store.s3[1]}" for one in
                               (wiring.identity.grants if wiring.identity else ())),
            "SESSIONS": wiring.sessions.uri if wiring.sessions else "",
            "MODEL": f"{wiring.model[0].provider}/{wiring.model[1]}" if wiring.model else "",
            "MODEL_KEY_SETTINGS": " ".join(keys),
            "KEY_ENV": " ".join(f"{settings[name.removesuffix('__CREDENTIALS') + '__PROVIDER'].upper()}_API_KEY"
                                for name in keys)}
    if place == "local":
        said |= {"ADDRESS": wiring.address or "", "PORT": str(agent.port or ""), "HOST": platform.ingress.host or "",
                 "IMAGE": f"{agent.id}:local", "CONTAINER": f"{said['PLATFORM']}-agent-{agent.id}"}
    else:
        said |= {"REGION": platform.objects.region if platform.objects else settings.get("OBJECTS__REGION", ""),
                 "REGISTRY": settings.get("PLATFORM__REGISTRY", "")}
        if place == "agentcore":
            said |= {"DISCOVERY": f"{platform.identity.issuer.rstrip('/')}/.well-known/openid-configuration",
                     "ALLOWED_CLIENTS": ",".join(platform.identity.audience)}
        else:  # eks: the agent at /<id> on the platform's load balancer
            said |= {"ADDRESS": wiring.address or "", "PORT": settings.get("AGENTS__PORT", ""),
                     "GRACE": settings.get("LIFECYCLE__GRACE_S", "")}
        if not said["REGISTRY"]:
            raise SystemExit(f"{folder.name} names no registry (PLATFORM__REGISTRY): nowhere to push the image")
    return said


def write(target: Path, files: dict[str, str]) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = target / name
        path.write_text(text)
        path.chmod(0o755 if name.endswith(".sh") else 0o644)


STEPS = {"up": "made and started (again: brought up to date), then checked",
         "check": "checked as a caller uses it", "status": "what of it is up",
         "removes": "what down.sh (--all) would remove, one line each",
         "down": "stopped (--all: its own pieces removed too; what it kept in the bucket stays)"}


def new(folder: Path, agent: str) -> Path:
    """The agent's deploy folder on the platform `folder`: deploy-agents/deploy-<agent>-<platform>/."""
    if not (ROOT / "agents" / agent / "agent.yaml").exists():
        raise SystemExit(f"No agent {agent!r}: agents/<agent>/agent.yaml")
    if not (folder / "bin" / "up.sh").exists():
        raise SystemExit(f"{folder.name}: not a deploy folder (no bin/up.sh)")
    place = folder.name.removeprefix("deploy-")
    target = HERE / f"deploy-{agent}-{place}"
    if target.exists():
        raise SystemExit(f"{target.relative_to(ROOT)} is there already")
    platform = folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder
    settings = (f"# {agent} hosted on {folder.name}: which agent (agents/<agent>/) and which platform (its deploy folder, "
                "from the\n# repository's root). No secret here.\n"
                f"AGENT={agent}\nPLATFORM_FOLDER={platform}\n")
    files = {"deploy.env.example": settings, "deploy.env": settings,
             ".gitignore": "# This deployment's settings and what its steps write (its wiring, its Terraform state): never "
                           "in git.\ndeploy.env\nout/\n",
             "README.md": f"""# {target.name}

The agent {agent} (agents/{agent}/) hosted on the platform {folder.name}: its own pieces made beside the platform's
shared ones, and run as a caller runs it. Written by deploy-agents/deploy_agent.py (`new`); its steps are the same in
every agent's folder, and what each place makes is said in deploy-agents/README.md.

| | |
|---|---|
| `deploy.env` | the agent and the platform's folder (`deploy.env.example`, copied) |
| `bin/up.sh` | the agent wired to the platform as its platform.env says now (the contract: each need unmet said), its pieces made, it started, then checked |
| `bin/check.sh` | wired again, then called as a caller calls it: no token refused, the platform's test person answered, the session kept |
| `bin/status.sh` | what of it is up |
| `bin/removes.sh [--all]` | what `down.sh [--all]` would remove |
| `bin/down.sh [--all]` | stopped; `--all`, its own pieces removed too. What it kept in the platform's bucket stays |
| `out/` | what its steps write: its wiring (`wiring.env`, `agent.env`), its Terraform state where its place has one |

Its model's key: `ANTHROPIC_API_KEY` in the environment (deploy-ui's, started with it), or typed in a terminal. It's
kept by the place (a secrets file locally, a secret of its own on AWS) and asked again only where none is kept.
"""}
    for step, what in STEPS.items():
        files[f"bin/{step}.sh"] = (f"#!/usr/bin/env bash\n# {step}: the agent {what}. The same in every agent's "
                                   "folder: a step of deploy-agents/agent.sh.\nset -euo pipefail\n"
                                   '# shellcheck source=/dev/null\n'
                                   f'. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" {step} "$@"\n')
    (target / "bin").mkdir(parents=True)
    write(target, files)
    return target


def wire(target: Path, plan: bool) -> None:
    """The agent's deploy folder wired: out/wiring.env and out/agent.env, from its platform's settings now."""
    given = platforms.read_env(target / "deploy.env")
    folder = (ROOT / given["PLATFORM_FOLDER"]).resolve()
    settings, wiring = wired(folder, given["AGENT"])
    kind = wiring.platform.ingress.kind
    if kind not in PLACES:
        raise SystemExit(f"{folder.name}: its way in is {kind!r}; agents are hosted where it's "
                         f"{' or '.join(PLACES)}")
    place = PLACES[kind]
    keys = model_keys(settings, wiring, place)
    said = {"PLACE": place} | values(folder, settings, wiring, place, keys)
    print(f"{wiring.agent.id} on {folder.name} ({place}), as its platform.env says now:")
    for name in ("SESSIONS", "MODEL", "IDENTITY", "GRANTS", "ADDRESS"):
        if said.get(name):
            print(f"  {name.lower()}: {said[name]}")
    if plan:
        return
    header = (f"# {wiring.agent.id} on {folder.name}: written by deploy-agents/deploy_agent.py (wire) from its "
              f"platform.env and agents/{wiring.agent.id}/,\n# each up and check; never by hand.\n")
    write(target / "out", {
        "wiring.env": header + "".join(f"{name}={shlex.quote(value)}\n" for name, value in said.items()),
        "agent.env": header + "# The agent's container's environment: the platform's settings, its own key named, "
                     "its own.\n" + "".join(line + "\n" for line in environment(settings, wiring, keys))})


def main() -> None:
    parser = argparse.ArgumentParser(prog="python3 deploy-agents/deploy_agent.py", description=__doc__.split("\n\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    made = steps.add_parser("new", help="an agent's deploy folder on a platform")
    made.add_argument("platform", help="the platform's deploy folder: deploy-local, deploy-agentcore, deploy-eks")
    made.add_argument("agent", help="an agent's id: agents/<agent>/")
    wiring = steps.add_parser("wire", help="an agent's deploy folder wired to its platform as it is now")
    wiring.add_argument("folder", help="the agent's deploy folder: deploy-agents/deploy-<agent>-<platform>")
    wiring.add_argument("--plan", action="store_true", help="say the wiring; write nothing")
    read = parser.parse_args()
    if read.step == "new":
        folder = Path(read.platform) if Path(read.platform).is_absolute() else ROOT / read.platform
        target = new(folder.resolve(), read.agent)
        print(f"Written: {target.relative_to(ROOT)}/ (deploy.env, README.md, bin/: {', '.join(STEPS)})")
    else:
        wire(Path(read.folder).resolve(), read.plan)


if __name__ == "__main__":
    main()
