import { useState } from "react";
import { ago, api, useApi } from "../api";
import { useMe } from "../auth";

type Row = {
  key: string; name: string; source: string; source_me: boolean; mine: boolean; covered: boolean; seen_by: string[];
  checked_at: number | null; last_heard: number | null; battery_mv: number | null; pct: number | null;
  state: string; text: string; hours_left: number | null; solar: boolean; clock: string | null;
  firmware: string | null; alerts: string[]; watch_only: boolean;
};
type Station = { id: string; name: string; me: boolean; version: string | null; sent_at: number; repeaters: number; stale: boolean };
type View = {
  enabled: boolean; code_set: boolean; state: string; error: string | null; last_sent: number | null;
  last_sync: number | null; peers: number; relay: string; demo?: boolean; stations: Station[]; repeaters: Row[];
};

function left(hours: number): string {
  if (hours < 1) return "under 1 h";
  return hours < 48 ? `${Math.round(hours)} h` : `${Math.round(hours / 24)} days`;
}

function outlook(r: Row): [string, string] {
  const urgent = r.hours_left != null && r.hours_left <= 48;
  switch (r.state) {
    case "draining": return [urgent ? "bad" : "warn", `About ${left(r.hours_left ?? 0)} left`];
    case "not_recharging": return [urgent ? "bad" : "warn", r.hours_left != null ? `Not recharging · ${left(r.hours_left)}` : "Not recharging"];
    case "solar_declining": return [urgent ? "bad" : "warn", `Nights getting lower · ${left(r.hours_left ?? 0)}`];
    case "solar_ok": return ["ok", "Recharges daily"];
    case "charging": return ["ok", "Charging"];
    case "steady": return ["ok", "Steady"];
    case "learning": return ["plain", "Learning"];
    default: return ["plain", "No reading"];
  }
}

/** Create a group, join one, or pass the code on. */
function Setup({ v, reload }: { v: View; reload: () => void }) {
  const me = useMe();
  const [code, setCode] = useState("");
  const [shown, setShown] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = (p: Promise<any>, done?: (r: any) => void) => {
    setBusy(true);
    setMsg(null);
    p.then((r) => (done?.(r), reload())).catch((e) => setMsg(e.message)).finally(() => setBusy(false));
  };
  if (!me?.is_admin) return v.enabled ? null : <div className="card"><div className="empty">Linked stations is off. An admin can turn it on here.</div></div>;
  if (!v.enabled) {
    return (
      <div className="card">
        <h2>Link this station with others</h2>
        <p className="muted" style={{ marginTop: 0 }}>
          Stations that share a group code pool what they know about repeaters: battery, forecast, clock and when each
          was last checked. A repeater you can't reach shows up with the reading from a station that can.
        </p>
        <div className="grid2">
          <div>
            <strong>Start a group</strong>
            <p className="small muted">Makes a new code. Give it to the people who run the other stations.</p>
            <button className="primary" disabled={busy} onClick={() => run(api<any>("/api/linked/create", { method: "POST" }), (r) => setShown(r.code))}>
              {busy ? "Working…" : "Create a group"}
            </button>
          </div>
          <form onSubmit={(e) => { e.preventDefault(); run(api("/api/linked/join", { method: "POST", body: { code } }), () => setCode("")); }}>
            <strong>Join a group</strong>
            <p className="small muted">Paste the code someone gave you.</p>
            <div className="row">
              <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="abcde-fghjk-mnpqr-stuvw-xyz23" aria-label="Group code" style={{ flex: 1 }} autoComplete="off" />
              <button disabled={busy || code.trim().length < 16}>Join</button>
            </div>
          </form>
        </div>
        {msg && <div className="note err-note" role="alert" style={{ marginTop: 10 }}>{msg}</div>}
        <div className="small faint" style={{ marginTop: 12 }}>
          What is shared: repeater names and keys, battery, forecast, clock, firmware and check times. Never shared: admin
          passwords, channel keys, positions, notes or messages. It is encrypted on this computer with a key made from
          the group code, so the relay that passes it along can't read it. Anyone with the code can read it, so share
          the code only with people you trust.
        </div>
      </div>
    );
  }
  return (
    <div className="card">
      <h2>
        Your group
        <span className={`pill ${v.state === "ok" ? "ok" : v.state === "error" ? "bad" : "plain"}`}>
          {v.state === "ok" ? "Linked" : v.state === "error" ? "Can't reach the relay" : "Connecting"}
        </span>
      </h2>
      {v.error && <div className="note err-note" role="alert">{v.error}</div>}
      <div className="small muted">Last sent {ago(v.last_sent)} · last read {ago(v.last_sync)} · sends every 15 minutes</div>
      <div className="row" style={{ marginTop: 10 }}>
        <button disabled={busy} onClick={() => run(api<any>("/api/linked/code"), (r) => setShown(r.code))}>Show group code</button>
        <button disabled={busy} onClick={() => run(api("/api/linked/sync", { method: "POST" }))}>Sync now</button>
        <span style={{ flex: 1 }} />
        <button className="danger" disabled={busy} onClick={() => {
          if (window.confirm("Leave the group? This station stops sharing, its summary is removed from the relay and the code is forgotten here."))
            run(api("/api/linked/leave", { method: "POST" }), () => setShown(null));
        }}>Leave group</button>
      </div>
      {shown && (
        <div className="note" style={{ marginTop: 10 }}>
          <div className="small muted">Group code. Give it to the other stations: Linked stations, Join a group.</div>
          <div className="row">
            <code style={{ fontSize: 16, userSelect: "all" }}>{shown}</code>
            <button className="small" onClick={() => navigator.clipboard?.writeText(shown).then(() => setMsg("Copied."))}>Copy</button>
            <button className="small" onClick={() => setShown(null)}>Hide</button>
          </div>
        </div>
      )}
      {msg && <div className="small muted" style={{ marginTop: 6 }}>{msg}</div>}
    </div>
  );
}

/** Every repeater across every linked station, soonest to run out first. */
export default function Linked() {
  const { data: v, error, reload } = useApi<View>("/api/linked", 60000);
  if (error) return <div className="err">{error}</div>;
  if (!v) return <div className="empty loading">Loading linked stations…</div>;
  const rows = v.repeaters;
  const others = v.stations.filter((s) => !s.me);
  const urgent = rows.filter((r) => r.hours_left != null && r.hours_left <= 48).length;
  const covered = rows.filter((r) => r.covered).length;
  return (
    <>
      <div className="top">
        <h1>Linked stations</h1>
        <span className="muted">One view of every repeater your group looks after</span>
      </div>
      {v.demo && <div className="note" style={{ marginBottom: 10 }}>Demo mode: the two other stations here are invented, to show what a linked group looks like.</div>}
      <div className="tiles">
        <div className="tile"><div className="k">Stations</div><div className="v">{v.stations.length}</div></div>
        <div className="tile"><div className="k">Repeaters</div><div className="v">{rows.length}</div></div>
        <div className="tile"><div className="k">Running out in 2 days</div><div className="v" style={{ color: urgent ? "var(--bad)" : undefined }}>{urgent}</div></div>
        <div className="tile"><div className="k">Covered by another station</div><div className="v" style={{ color: covered ? "var(--ok)" : undefined }}>{covered}</div></div>
      </div>
      <div className="card tablewrap" style={{ padding: 0 }}>
        <table>
          <thead><tr><th>Repeater</th><th>Battery</th><th>Outlook</th><th>Clock</th><th>Checked</th><th>Checked by</th></tr></thead>
          <tbody>
            {rows.map((r) => {
              const [cls, label] = outlook(r);
              return (
                <tr key={r.key}>
                  <td>
                    <div>{r.name}{r.mine && <span className="pill plain" style={{ marginLeft: 6 }}>Yours</span>}</div>
                    <div className="small faint mono">{r.key.slice(0, 2).toUpperCase()} · {r.key.slice(0, 8)}{r.firmware ? ` · ${r.firmware}` : ""}</div>
                  </td>
                  <td>
                    {r.battery_mv ? `${(r.battery_mv / 1000).toFixed(2)} V` : "—"}{r.pct != null ? ` · ${Math.round(r.pct)}%` : ""}
                    {r.pct != null && <div className="bar"><i style={{ width: `${r.pct}%`, background: r.pct < 25 ? "var(--bad)" : r.pct < 50 ? "var(--warn)" : "var(--ok)" }} /></div>}
                  </td>
                  <td><span className={`pill ${cls}`} title={r.text}>{label}</span>{r.solar && <span className="pill info" style={{ marginLeft: 4 }}>Solar</span>}</td>
                  <td>{r.clock ? <span className="pill warn">{r.clock}</span> : <span className="faint">On time</span>}</td>
                  <td>{r.checked_at ? ago(r.checked_at) : r.last_heard ? `heard ${ago(r.last_heard)}` : "—"}</td>
                  <td>
                    {r.source_me ? "This station" : r.source}
                    {r.covered && <div className="small" style={{ color: "var(--ok)" }}>This station couldn't reach it</div>}
                    {r.seen_by.length > 1 && !r.covered && <div className="small faint">also {r.seen_by.length - 1} other{r.seen_by.length > 2 ? "s" : ""}</div>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {rows.length === 0 && <div className="empty" style={{ padding: 16 }}>No repeaters yet. Add yours on the My fleet page; linked stations add theirs.</div>}
      </div>
      <div className="grid2">
        <div className="card">
          <h2>Stations in the group</h2>
          <table>
            <thead><tr><th>Station</th><th>Repeaters</th><th>Last update</th></tr></thead>
            <tbody>
              {v.stations.map((s) => (
                <tr key={s.id}>
                  <td>{s.name}{s.me && <span className="pill plain" style={{ marginLeft: 6 }}>This one</span>}</td>
                  <td>{s.repeaters}</td>
                  <td>{s.me ? "now" : ago(s.sent_at)}{s.stale && <span className="pill warn" style={{ marginLeft: 6 }}>Out of date</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {v.enabled && others.length === 0 && <div className="small muted" style={{ marginTop: 8 }}>No other station has joined yet. Give them the group code.</div>}
        </div>
        {!v.demo && <Setup v={v} reload={reload} />}
        {v.demo && <div className="card"><h2>Setting it up</h2><p className="muted">On a real station, one person creates a group and passes the code to the others. Everything shared is encrypted with that code before it leaves the computer.</p></div>}
      </div>
    </>
  );
}
