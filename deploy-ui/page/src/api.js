// deploy-ui's calls (server.py), from its own page: the token in its cookie (HttpOnly, SameSite=Strict, set as the
// server's printed address is opened), sent with each call by the browser; a call refused for it (401) is
// `Unsigned`, the page then asking for that address.
export class Unsigned extends Error {}

async function call(path, options = {}) {
  const answered = await fetch(path, { credentials: "same-origin", cache: "no-store", ...options });
  if (answered.status === 401) throw new Unsigned("deploy-ui's token: open the address it printed");
  const body = await answered.json().catch(() => ({}));
  return { status: answered.status, body };
}

const of = (folder) => `folder=${encodeURIComponent(folder)}`;

// the deploy folders: each {name, about, settings ([[key, value]], or null: no deploy.env), example, actions,
// status, removes}
export const folders = async () => {
  const { status, body } = await call("/api/folders");
  if (status !== 200) throw new Error(body.error ?? `the folders: ${status}`);
  return body;
};
// its bin/status.sh's answer: {said, code, errors}, or {error} (409: a run of it going on)
export const status = async (folder) => (await call(`/api/status?${of(folder)}`)).body;
// what its bin/down.sh (all: --all) takes away: bin/removes.sh's {said, code, errors}, or {error}
export const removes = async (folder, all) => (await call(`/api/removes?${of(folder)}&all=${all ? 1 : 0}`)).body;
// the runs its logs show, each {id, folder, action, started, ended, about} (ended: null while it runs)
export const runs = async () => (await call("/api/runs")).body;
// a run asked for: {status: 202, body: {id, ...}}, or {error} (409: another going on; 400, 404: refused)
export const start = async (folder, action) => call("/api/runs", {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ folder, action }),
});
// a run's lines from its first, each as it comes, till its end ({end}); the stop it returns. A stream dropped is
// opened again by the browser and sent from the first line again: {reset} as each opens, to start the lines afresh.
export const follow = (id, each) => {
  const source = new EventSource(`/api/runs/${encodeURIComponent(id)}`);
  source.onopen = () => each({ reset: true });
  source.onmessage = (message) => {
    const event = JSON.parse(message.data);
    each(event);
    if ("end" in event) source.close();
  };
  source.onerror = () => { if (source.readyState === EventSource.CLOSED) each({ end: null, lost: true }); };
  return () => source.close();
};
