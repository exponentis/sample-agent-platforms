# deploy-openhands-shop-agentcore

The agent openhands-shop (agents/openhands-shop/) hosted on the platform deploy-agentcore: its own pieces made beside the platform's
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
