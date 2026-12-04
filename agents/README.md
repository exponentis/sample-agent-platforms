# agents

Each folder is one agent, its id the folder's name: a framework's own agent, nothing of a platform in it.

| Agent | Framework | What it is |
|---|---|---|
| `strands-shop` | Strands | a shop's assistant: two tools (`order_status`, `stock_level`) and two skills (exchanges, gift wrap) |
| `openhands-shop` | OpenHands | the same assistant, on OpenHands: its tools, its skills loader, its conversations |

An agent's folder:

| | |
|---|---|
| `agent.yaml` | what it is (`build.entry`, `module:name`: the native agent, or what the framework's runner takes) and what it needs (`needs`: `sessions`, its part of the platform's sessions store; a `model`, else the platform's default) |
| `agent.env` | how it's built and deployed: `BUILD__FRAMEWORK`, `BUILD__PYTHON` (the image's), `DEPLOY__PORT` (where a local deploy publishes it); any other line is given to its container as it is (OpenHands': its banner off, LiteLLM's prices read locally). No secret, and no platform setting |
| its module, `skills/` | the agent's code, as its framework has it. It reads its wiring (`platforms.here()`): its model and its key, its sessions' place |

Where it's hosted is a deploy folder of its own, in [deploy-agents](../deploy-agents/README.md): one per agent and
platform, run from deploy-ui. Its model's key is never in the folder: each place gives the agent its own (a secrets
file locally, a secret of its own on AWS), and the platform's settings name where it is.
