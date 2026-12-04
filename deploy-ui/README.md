# deploy-ui

A page on this machine for the deploy folders beside it (deploy-local, deploy-eks, deploy-agentcore, and any other
`deploy-*` folder with a `bin/up.sh`), and those one level inside a folder beside it: an agent's on a platform,
`deploy-agents/deploy-<agent>-<platform>`, of the same shape. It runs only each folder's own scripts and knows nothing
of what they deploy: a new folder with the same scripts shows up without a change here.

| A folder's script | On the page |
|---|---|
| `bin/up.sh` | Up |
| `bin/check.sh` | Check |
| `bin/down.sh`, `bin/down.sh --all` | Down, Down --all; each confirmed first with what it takes away |
| `bin/removes.sh [--all]` | what's listed in that confirmation |
| `bin/status.sh` | Status, asked as the folder is picked and after each run |

A script a folder doesn't have is a button that's off. Its settings, `deploy.env`, are shown, never changed here: a
value whose name says it's a secret (`SECRET`, `PASSWORD`, `TOKEN`...) is shown as hidden, though none belongs there.

## Running it

```bash
deploy-ui/page/build.sh          # the page, once and after a change to it: node in a container
python3 deploy-ui/server.py      # [--port 8791] [--folder PATH ...] [--logs PATH]
```

It prints its address with a token, once; the token is a secret. Opened, the address leaves the token in a cookie and
the page opens. Without `--folder`, the folders are the `deploy-*` that have `bin/up.sh`, beside `deploy-ui` or one
level inside a folder beside it; their names are unique.

Needs: Python 3.9 or later (its standard library alone), and what the folders' scripts need (Docker, Terraform,
kubectl, the AWS CLI signed in: each folder's README). Docker for the page's build.

## Runs

One run at a time, of any folder. A run is a process of its own, in a session of its own, writing straight to its
log in `logs/` (`<time>-<folder>-<action>.log`, never in git): it goes on when the page is closed, and when the server
is stopped too; started again, the server reads the logs, shows each run as it ended, and follows one still going.
The page shows each run's lines live and those before it.

While a folder's run goes on, its status and what it would take away aren't asked (its scripts run Terraform in the
same folder). Status can take a minute: a Terraform folder's script initializes each stack first.

A script that asks for something typed (deploy-agentcore and deploy-eks with `IDENTITY=own` ask for the agents'
client secret; an agent's up its model's key, where none is kept) can't ask here: it has no terminal, and fails
saying so. Run it in a terminal, or start the server with the value in its environment (`AGENTS_CLIENT_SECRET`,
`ANTHROPIC_API_KEY`).

## Security

The server listens on the loopback alone. A call whose Host isn't its own is refused (a name rebound to the loopback),
one from another page refused by its Origin; every call but the page's own files needs the token (its cookie:
HttpOnly, SameSite=Strict). Its answers say no other page may frame it and the page loads nothing from elsewhere. It
runs nothing but the four actions' scripts and the two asked ones, in the folder they belong to; no value the page
sends reaches a command line.

## Files

```
server.py            the server: the folders, their scripts asked and run, the runs' logs followed
page/                the page: React, Vite, Tailwind; the admin console's theme and shadcn components, copied in
page/build.sh        built into page/dist (node:22-alpine, packages as page/package-lock.json pins them)
logs/                each run's log, made as it runs
```
