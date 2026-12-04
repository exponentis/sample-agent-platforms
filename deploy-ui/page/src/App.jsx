// deploy-ui's page: the deploy folders, the one picked with its settings (deploy.env, shown), its status (its
// bin/status.sh), and Up, Check, Down and Down --all, each its own script; a down confirmed with what it takes away
// (bin/removes.sh); each run's lines live, and those before it. Built from what the folders have alone: nothing here
// knows what a folder deploys. The admin console's look (its theme and shadcn components, copied in).
import { CheckCheckIcon, LoaderIcon, PlayIcon, RefreshCwIcon, ServerIcon, SquareIcon, Trash2Icon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import * as api from "./api.js";

const ASKED = new URLSearchParams(location.search).get("folder");  // `/?folder=deploy-eks`: the address follows
const SELECT = "bg-background hover:bg-muted h-8 min-w-0 rounded-md border px-2 text-sm font-medium";
const DOWNS = { down: { script: "bin/down.sh", all: false }, "down-all": { script: "bin/down.sh --all", all: true } };

export default function App() {
  const [folders, setFolders] = useState(null), [problem, setProblem] = useState(null);
  const [picked, setPicked] = useState(null);
  const [states, setStates] = useState({});  // by folder: its last status ({asking} while asked)
  const [runs, setRuns] = useState([]), [shown, setShown] = useState(null);  // the runs; the one whose lines show
  const [asking, setAsking] = useState(null);  // a down being confirmed: {action, removes}
  const failed = (wrong) => setProblem(wrong instanceof api.Unsigned ? "unsigned" : String(wrong.message ?? wrong));

  useEffect(() => {
    api.folders().then((said) => {
      setFolders(said);
      const names = said.map((one) => one.name);
      setPicked(names.includes(ASKED) ? ASKED : names[0]);
    }, failed);
    api.runs().then((listed) => {
      setRuns(listed);
      if (listed.length) setShown(listed[listed.length - 1].id);
    }, failed);
  }, []);

  const refresh = async (name = picked) => {  // its status, as its bin/status.sh says it
    setStates((all) => ({ ...all, [name]: { ...all[name], asking: true } }));
    try {
      const said = await api.status(name);
      setStates((all) => ({ ...all, [name]: said }));
    } catch (wrong) { failed(wrong); }
  };

  useEffect(() => {  // the address says what's shown; its status asked as it's picked, once
    if (!picked) return;
    history.replaceState(null, "", `/?folder=${encodeURIComponent(picked)}`);
    if (!states[picked]) refresh(picked);
  }, [picked]);  // eslint-disable-line

  const going = runs.find((one) => one.ended === null);
  const begin = async (action) => {
    const { status, body } = await api.start(picked, action).catch((wrong) => { failed(wrong); return {}; });
    if (status !== 202) { setProblem(body?.error ?? `the run: ${status}`); return; }
    setRuns((all) => [...all, body]);
    setShown(body.id);
  };
  const latest = useRef({});  // what a run's end reads: the runs as they are then
  latest.current = { runs };
  const ended = (id, code) => {  // a run ended: its folder's status asked again
    const run = latest.current.runs.find((one) => one.id === id);
    setRuns((all) => all.map((one) => one.id === id ? { ...one, ended: code } : one));
    if (run && run.ended === null) refresh(run.folder);
  };
  const down = async (action) => {
    setAsking({ action, removes: null });
    const said = await api.removes(picked, DOWNS[action].all).catch((wrong) => ({ error: String(wrong) }));
    setAsking((now) => now?.action === action ? { ...now, removes: said } : now);
  };

  if (problem === "unsigned") {
    return <Centered>Not signed in to deploy-ui: open the address it printed as it started (its token in it).</Centered>;
  }
  if (!folders) return <Centered>{problem ?? "Reading the deploy folders..."}</Centered>;
  const folder = folders.find((one) => one.name === picked);
  const state = states[picked];
  const can = (action) => folder?.actions.includes(action) && folder.settings !== null && !going;
  return (
    <div className="bg-background text-foreground flex min-h-dvh flex-col lg:h-dvh">
      <header className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <ServerIcon className="text-muted-foreground size-5 shrink-0" />
        <span className="text-sm font-semibold">Deploy console</span>
        <select aria-label="Folder" value={picked ?? ""} onChange={(e) => setPicked(e.target.value)} className={SELECT}>
          {folders.map((one) => <option key={one.name} value={one.name}>{one.name}</option>)}
        </select>
        {folder?.status && <Button variant="outline" size="sm" onClick={() => refresh()}
          disabled={state?.asking}><RefreshCwIcon />Status</Button>}
      </header>
      {problem && <p className="border-b px-4 py-2 text-xs text-red-600" role="alert">{problem}
        <button className="ml-2 underline" onClick={() => setProblem(null)}>Dismiss</button></p>}
      {going && <p className="border-b px-4 py-2 text-xs"><LoaderIcon className="mr-1 inline size-3 animate-spin" />
        A run is going on: {going.about}</p>}
      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <main className="min-w-0 flex-1 divide-y lg:overflow-auto">
          {folder && <section data-slot="folder" className="flex flex-col gap-2 px-4 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-sm font-medium">{folder.name}</span>
              <div className="ml-auto flex flex-wrap justify-end gap-1">
                <Button size="sm" onClick={() => begin("up")} disabled={!can("up")}><PlayIcon />Up</Button>
                <Button variant="outline" size="sm" onClick={() => begin("check")} disabled={!can("check")}>
                  <CheckCheckIcon />Check</Button>
                <Button variant="destructive" size="sm" onClick={() => down("down")} disabled={!can("down")}>
                  <SquareIcon />Down</Button>
                <Button variant="destructive" size="sm" onClick={() => down("down-all")} disabled={!can("down-all")}>
                  <Trash2Icon />Down --all</Button>
              </div>
            </div>
            {folder.about && <p className="text-muted-foreground text-xs">{folder.about}</p>}
          </section>}
          {folder && <section className="flex flex-col gap-1 px-4 py-3">
            <span className="text-sm font-medium">Settings <span className="text-muted-foreground text-xs font-normal">
              deploy.env, changed in the file</span></span>
            {folder.settings === null
              ? <p className="text-xs text-amber-600">No deploy.env: copy {folder.example ? "deploy.env.example" : "its example"} to
                deploy.env in {folder.name} and fill it in. Nothing runs till then.</p>
              : <ul className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5 font-mono text-xs">
                {folder.settings.map(([key, value]) => [
                  <li key={`${key}-k`} className="text-muted-foreground">{key}</li>,
                  <li key={`${key}-v`} className="break-all">{value}</li>])}
              </ul>}
          </section>}
          {folder?.status && <section className="flex flex-col gap-1 px-4 py-3">
            <span className="text-sm font-medium">Status <span className="text-muted-foreground text-xs font-normal">
              bin/status.sh</span></span>
            <Said state={state} />
          </section>}
        </main>
        <aside className="flex min-h-80 min-w-0 flex-col border-t lg:w-[50%] lg:border-t-0 lg:border-l">
          <div className="flex items-center gap-2 border-b px-4 py-2">
            <span className="text-sm font-medium">Runs</span>
            <select aria-label="Run" value={shown ?? ""} onChange={(e) => setShown(e.target.value)}
                    className={`${SELECT} max-w-full flex-1 font-normal`} disabled={!runs.length}>
              {!runs.length && <option value="">None yet</option>}
              {[...runs].reverse().map((one) => <option key={one.id} value={one.id}>
                {one.ended === null ? "▶ " : one.ended ? "✕ " : "✓ "}{one.about}</option>)}
            </select>
          </div>
          {shown && <Lines key={shown} id={shown} ended={ended} />}
        </aside>
      </div>
      <Dialog open={!!asking} onOpenChange={(open) => !open && setAsking(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{asking && DOWNS[asking.action].script} in {picked}?</DialogTitle>
            <DialogDescription>What it takes away (bin/removes.sh{asking && DOWNS[asking.action].all ? " --all" : ""}):</DialogDescription>
          </DialogHeader>
          <Removes said={asking?.removes} />
          <DialogFooter>
            <Button variant="outline" onClick={() => setAsking(null)}>Cancel</Button>
            <Button variant="destructive" disabled={!removed(asking?.removes) || !!going} onClick={() => {
              const { action } = asking;
              setAsking(null);
              begin(action);
            }}>{asking?.action === "down-all" ? "Down --all" : "Down"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

const removed = (said) => said && !said.error && said.code === 0;

function Said({ state }) {
  if (!state || state.asking) return <p className="text-muted-foreground text-xs">
    <LoaderIcon className="mr-1 inline size-3 animate-spin" />Asking...</p>;
  if (state.error) return <p className="text-xs text-amber-600">{state.error}</p>;
  return <>
    <pre className="bg-muted overflow-auto rounded-md p-2 font-mono text-xs whitespace-pre-wrap">{state.said || "(nothing said)"}</pre>
    {state.code !== 0 && <pre className="text-xs whitespace-pre-wrap text-red-600">exit {state.code}{state.errors ? `: ${state.errors}` : ""}</pre>}
  </>;
}

function Removes({ said }) {
  if (!said) return <p className="text-muted-foreground text-xs"><LoaderIcon className="mr-1 inline size-3 animate-spin" />
    Asking bin/removes.sh...</p>;
  if (said.error) return <p className="text-xs text-red-600">{said.error}</p>;
  if (said.code !== 0) return <pre className="max-h-48 overflow-auto text-xs whitespace-pre-wrap text-red-600">
    exit {said.code}: {said.errors || said.said}</pre>;
  const lines = said.said.split("\n").filter(Boolean);
  if (!lines.length) return <p className="text-xs">Nothing: none of it is up.</p>;
  return <ul className="bg-muted max-h-80 overflow-auto rounded-md p-2 font-mono text-xs">
    {lines.map((one, i) => <li key={i} className="whitespace-pre">{one}</li>)}</ul>;
}

function Lines({ id, ended }) {
  const [lines, setLines] = useState([]), [end, setEnd] = useState(null);
  const bottom = useRef(null);
  useEffect(() => api.follow(id, (event) => {
    if (event.reset) setLines([]);
    if ("line" in event) setLines((all) => [...all, event.line]);
    if ("end" in event) { setEnd(event); if (event.end !== null) ended(id, event.end); }
  }), [id]);  // eslint-disable-line
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [lines, end]);
  return (
    <div className="min-h-0 flex-1 overflow-auto p-4">
      <pre className="font-mono text-xs leading-5 whitespace-pre-wrap">{lines.join("\n")}</pre>
      {end && <p className={`mt-2 font-mono text-xs ${end.end === 0 ? "text-green-600" : "text-red-600"}`}>
        {end.lost ? "the stream was lost: pick the run again to follow it" : end.end === 0 ? "done: exit 0"
          : end.end === -1 ? "ended with no exit written (killed)" : `failed: exit ${end.end}`}</p>}
      {!end && <LoaderIcon className="text-muted-foreground mt-2 size-3 animate-spin" />}
      <div ref={bottom} />
    </div>
  );
}

function Centered({ children }) {
  return <div className="bg-background text-muted-foreground flex min-h-dvh items-center justify-center p-4 text-sm">
    {children}</div>;
}
