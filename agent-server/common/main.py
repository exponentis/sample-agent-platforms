"""The entry point: the app's native agent, invoked by its framework's runner (Agent.from_native), behind the server
(server.py), on its platform (platforms.py): the platform's settings the process's environment (docker/platform.env's
names), the agent the folder AGENT__FOLDER names (agents/<id>/), the two wired by their contract
(`platforms.here()`). Nothing of a build, nor of the platform's own runs (events, draining, load reports, a durable
executor).

    AGENT__FOLDER=agents/strands-shop python -m main --port 8081   # the platform's settings set; src/ and the app
    python -m main --help                                          # importable

From the platform: who's calling (`identity`: each call's token checked, its subject the user), the browsers'
origins (`ingress.origins`), a refusal's status (`ingress.refusal_status`: 200 on AgentCore Runtime), how long a
stopping server waits for its runs (`lifecycle.grace_s`). From the agent: its framework and its entry (`module:name`,
as its runner takes it: Strands, a function of a user's session giving its Agent; or a mapping, `native` that and the
rest what else its runner takes, OpenHands' `ended`, say). What the app's module reads of its own (its model, its
part of the sessions store), it reads from its wiring too (`platforms.here()`).
The process's own: --host (127.0.0.1; in a container, 0.0.0.0, its port published) and --port (8000).
"""
from __future__ import annotations

import argparse
import importlib
from collections.abc import Mapping, Sequence

from starlette.applications import Starlette

from invoke_dsl import FRAMEWORKS, Agent
from platforms import Platform, Wiring, here
from run_types import Conflict, NotOffered
from server import app, serve
from tokens import Tokens

REFUSED = (ValueError, TypeError, NotOffered)  # 400: an event that isn't one, or asks what the framework hasn't


def arguments(given: Sequence[str] | None = None) -> argparse.Namespace:
    """The command line's (`given`, else the process's)."""
    parser = argparse.ArgumentParser(prog="python -m main", description="An app's native agent, served over HTTP, "
                                     "on its platform (its settings, AGENT__FOLDER).")
    parser.add_argument("--host", default="127.0.0.1", help="the address served (default: this machine's own)")
    parser.add_argument("--port", type=int, default=8000)
    return parser.parse_args(given)


def agent(wiring: Wiring) -> Agent:
    """The wired agent's native agent (its entry, `module:name`), invoked by its framework's runner."""
    one = wiring.agent
    if one.framework not in FRAMEWORKS:
        raise ValueError(f"{one.id}: no runner for {one.framework!r} ({', '.join(sorted(FRAMEWORKS))})")
    module, _, name = one.entry.partition(":")
    own = getattr(importlib.import_module(module), name)
    given = dict(own) if isinstance(own, Mapping) else {"native": own}
    return Agent.from_native(one.framework, given.pop("native"), id=one.id, **given)


def served(made: Agent, platform: Platform) -> Starlette:
    """The agent behind the server, as its platform has it."""
    identity = platform.identity
    tokens = Tokens(identity.issuer, identity.jwks, identity.audience, identity.user_claim)
    return app(made.as_function(), made.as_stream() if "stream" in made.supports else None, identity=tokens.user,
               about={"framework": made.engine}, refused=REFUSED, conflicts=(Conflict,),
               refused_status=platform.ingress.refusal_status, origins=list(platform.ingress.origins),
               background=made.background, closed=made.close)  # closed as serving ends


def main(given: Sequence[str] | None = None, wiring: Wiring | None = None) -> None:
    read = arguments(given)
    wiring = wiring or here()
    made = agent(wiring)
    serve(served(made, wiring.platform), read.port, read.host, stopping=made.stop_all,
          grace=wiring.platform.lifecycle.grace_s)


if __name__ == "__main__":
    main()
