import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { setUnits, Units, useUnits } from "../units";
import RadioCard from "./RadioCard";
import { LookGallery } from "./ThemePicker";
import "./wizard.css";

export const SETUP_DONE = "notoryx-ops-setup-done";

export function setupDone(): boolean {
  try {
    return localStorage.getItem(SETUP_DONE) === "1";
  } catch {
    return true;
  }
}

const STEPS = ["Welcome", "Radio", "Ready"];

/** Three short steps for a new station: a name and a look, a radio, then where to go first. */
export default function SetupWizard({ onClose }: { onClose: () => void }) {
  const [step, setStep] = useState(0);
  const [s, setS] = useState<any>(null);
  const [name, setName] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const units = useUnits();
  const nav = useNavigate();

  useEffect(() => {
    api<any>("/api/settings")
      .then((d) => (setS(d), setName(d.station.name || "")))
      .catch((e) => setErr(e.message));
  }, []);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && finish();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, []);

  function finish(to?: string) {
    localStorage.setItem(SETUP_DONE, "1");
    onClose();
    if (to) nav(to);
  }

  function saveName() {
    if (!s || name.trim() === (s.station.name || "")) return setStep(1);
    setBusy(true);
    api<any>("/api/settings", { method: "PUT", body: { station: { ...s.station, name: name.trim(), admin_token: null } } })
      .then((r) => (setS(r.settings), setStep(1)))
      .catch((e) => setErr(e.message))
      .finally(() => setBusy(false));
  }

  const set = (path: string, value: unknown) => {
    const [a, b] = path.split(".");
    setS((x: any) => ({ ...x, [a]: b ? { ...x[a], [b]: value } : value }));
  };

  return (
    <div className="wiz-back" role="dialog" aria-modal="true" aria-labelledby="wiz-title">
      <div className="wiz">
        <div className="wiz-steps" aria-label="Setup steps">
          {STEPS.map((t, i) => (
            <div key={t} className={`wiz-step${i === step ? " on" : ""}${i < step ? " done" : ""}`} aria-current={i === step ? "step" : undefined}>
              <span className="wiz-num">{i < step ? "✓" : i + 1}</span>
              {t}
            </div>
          ))}
          <span style={{ flex: 1 }} />
          <button className="health-x" aria-label="Close setup" onClick={() => finish()}>×</button>
        </div>
        {err && <div className="note err-note" role="alert">{err}</div>}
        {!s && !err && <div className="empty loading">Loading…</div>}

        {s && step === 0 && (
          <div className="wiz-body">
            <img src="/icon.svg" alt="" className="wiz-logo" />
            <h1 id="wiz-title">Welcome to NOTORYX Ops</h1>
            <p className="muted">
              Your own mesh operations centre: a live map of everything your radio hears, the health of your repeaters,
              and tools to find out how far you reach. Two minutes to set up.
            </p>
            <label className="field">
              <span className="flabel">Station name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Home station" autoFocus />
              <span className="fhint">Shown on the dashboard and in alerts. Nothing is sent anywhere.</span>
            </label>
            <div className="row" role="radiogroup" aria-label="Distance units" style={{ margin: "12px 0" }}>
              <span className="small muted">Distances</span>
              {([["metric", "Kilometres"], ["imperial", "Miles"]] as [Units, string][]).map(([u, l]) => (
                <button key={u} role="radio" aria-checked={units === u} className={units === u ? "primary" : ""} onClick={() => setUnits(u)}>{l}</button>
              ))}
            </div>
            <div className="flabel" style={{ marginBottom: 6 }}>Pick a look</div>
            <LookGallery />
            <div className="wiz-foot">
              <button onClick={() => finish()}>Skip setup</button>
              <span style={{ flex: 1 }} />
              <button className="primary" disabled={busy} onClick={saveName}>{busy ? "Saving…" : "Next: radio"}</button>
            </div>
          </div>
        )}

        {s && step === 1 && (
          <div className="wiz-body">
            <h1 id="wiz-title">Connect your radio</h1>
            <p className="muted">
              Plug in a MeshCore companion radio by USB, or pick it over Bluetooth or Wi-Fi. No radio yet? Skip this:
              the station can still show traffic from MQTT feeds, and you can add a radio later in Settings.
            </p>
            <RadioCard r={s.radio} set={set} onSaved={(radio) => setS((x: any) => ({ ...x, radio }))} onError={setErr} />
            <div className="wiz-foot">
              <button onClick={() => setStep(0)}>Back</button>
              <span style={{ flex: 1 }} />
              <button className="primary" onClick={() => setStep(2)}>{s.radio.transport === "none" ? "Skip for now" : "Next"}</button>
            </div>
          </div>
        )}

        {s && step === 2 && (
          <div className="wiz-body">
            <h1 id="wiz-title">You're ready</h1>
            <p className="muted">Here's where to start. Everything else is in the sidebar.</p>
            <div className="wiz-cards">
              <button className="wiz-card" onClick={() => finish("/")}>
                <strong>Live map</strong>
                <span>Watch packets arrive and see every node your radio hears.</span>
              </button>
              <button className="wiz-card" onClick={() => finish("/doctor")}>
                <strong>Mesh Doctor</strong>
                <span>A health grade for your local mesh, with what to fix first.</span>
              </button>
              <button className="wiz-card" onClick={() => finish("/fleet")}>
                <strong>My fleet</strong>
                <span>Add your repeaters to track battery, noise and uptime.</span>
              </button>
              <button className="wiz-card" onClick={() => finish("/reach")}>
                <strong>Reach</strong>
                <span>Find out who hears you and trace routes across the mesh.</span>
              </button>
            </div>
            <div className="wiz-foot">
              <button onClick={() => setStep(1)}>Back</button>
              <span style={{ flex: 1 }} />
              <button className="primary" onClick={() => finish()}>Open the dashboard</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
