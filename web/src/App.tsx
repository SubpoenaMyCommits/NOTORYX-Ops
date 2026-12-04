import { useEffect, useRef, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { useApi, useConnected } from "./api";
import { LookButton } from "./components/ThemePicker";
import HealthBanner from "./components/HealthBanner";
import NavIcon from "./components/NavIcon";
import SetupWizard, { setupDone } from "./components/SetupWizard";
import LiveMap from "./pages/LiveMap";
import Packets from "./pages/Packets";
import Nodes from "./pages/Nodes";
import Channels from "./pages/Channels";
import Fleet from "./pages/Fleet";
import Linked from "./pages/Linked";
import Observers from "./pages/Observers";
import Coverage from "./pages/Coverage";
import Analytics from "./pages/Analytics";
import Alerts from "./pages/Alerts";
import Station from "./pages/Station";
import Settings from "./pages/Settings";
import Login from "./pages/Login";
import Field from "./pages/Field";
import Survey from "./pages/Survey";
import PublicMap from "./pages/PublicMap";
import Reach from "./pages/Reach";
import Doctor from "./pages/Doctor";
import Links from "./pages/Links";
import Kiosk, { batteryPercent } from "./pages/Kiosk";
import { signOut, useMe } from "./auth";

const NAV: [string, [string, string][]][] = [
  ["Live", [["/", "Live map"], ["/packets", "Packets"], ["/nodes", "Nodes"], ["/channels", "Channels"]]],
  ["Network", [["/doctor", "Mesh Doctor"], ["/links", "Link map"], ["/observers", "Observers"], ["/coverage", "Coverage"], ["/analytics", "Analytics"], ["/reach", "Reach"], ["/field", "Field work"]]],
  ["Fleet", [["/fleet", "My fleet"], ["/linked", "Linked stations"], ["/alerts", "Alerts"]]],
  ["System", [["/station", "Station"], ["/kiosk", "Kiosk screen"], ["/settings", "Settings"]]],
];

export default function App() {
  const loc = useLocation();
  const me = useMe();
  if (loc.pathname === "/public") return <PublicMap />;
  // Survey mode must open with no signal, when the station can't say who is signed in.
  if (loc.pathname === "/survey") return me?.accounts_on && !me.user ? <Login publicMap={false} /> : <Survey />;
  if (!me) return <div className="empty" style={{ padding: 24 }}>Loading…</div>;
  if (me.accounts_on && !me.user) return <Login publicMap={me.public_map} />;
  if (loc.pathname === "/kiosk") return <Kiosk />;
  return <Dashboard />;
}

function Dashboard() {
  const me = useMe();
  const live = useConnected();
  const { data: open } = useApi<any[]>("/api/alerts?open=true", 30000);
  const { data: info } = useApi<any>("/api/station", 15000);
  const { data: addons } = useApi<any[]>("/api/addons");
  const { data: health } = useApi<any>("/api/station/radio", 120000);
  const battery = batteryPercent(health?.battery_mv);
  const { data: upd } = useApi<any>(me?.is_admin ? "/api/updates" : null, 6 * 3600 * 1000);
  const update = upd?.newer ? upd.latest?.version : null;
  const addonUpdates = ((upd?.addons || []) as any[]).filter((a) => a.newer).length;
  const updateText = update ? `Version ${update} is ready` : addonUpdates ? `${addonUpdates} add-on update${addonUpdates > 1 ? "s" : ""}` : null;
  const [wizard, setWizard] = useState(false);
  const asked = useRef(false);
  // A brand-new station (no radio, no feeds) opens the setup guide once. Station › Setup guide opens it again.
  useEffect(() => {
    if (asked.current || !info || !me) return;
    asked.current = true;
    if (me.is_admin && !setupDone() && !info.demo && info.radio?.transport === "none" && (info.mqtt || []).length === 0) setWizard(true);
  }, [info, me]);
  useEffect(() => {
    const open = () => setWizard(true);
    window.addEventListener("notoryx-setup", open);
    return () => window.removeEventListener("notoryx-setup", open);
  }, []);
  const loc = useLocation();
  const full = loc.pathname === "/" || loc.pathname === "/coverage" || loc.pathname === "/links";
  return (
    <div className="shell">
      <nav className="side" aria-label="Pages">
        <div className="brand">
          <img src="/icon.svg" alt="" />
          <span>NOTORYX Ops</span>
        </div>
        {NAV.map(([group, items]) => (
          <div key={group} className="navgroup" role="group" aria-labelledby={`nav-${group}`}>
            <div className="navhead" id={`nav-${group}`}>{group}</div>
            {items.map(([to, label]) => (
              <NavLink key={to} to={to} end={to === "/"}>
                <NavIcon to={to} />
                {label}
                {to === "/alerts" && open && open.length > 0 && <span className="count pill warn">{open.length}</span>}
                {to === "/settings" && updateText && <span className="count update-dot" role="img" aria-label="Update available" />}
              </NavLink>
            ))}
          </div>
        ))}
        {(addons || []).some((a) => a.page) && (
          <div className="navgroup" role="group" aria-labelledby="nav-addons">
            <div className="navhead" id="nav-addons">Add-ons</div>
            {(addons || []).filter((a) => a.page).map((a) => (
              <a key={a.id} href={a.page} title={`Add-on, ${a.license}`}>
                {a.name}
              </a>
            ))}
          </div>
        )}
        <div className="foot">
          {updateText && (
            <NavLink to="/settings#set-updates" className="update-badge" title="Open Settings to install it">
              <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
                <circle cx="8" cy="8" r="7" fill="none" stroke="currentColor" strokeWidth="1.5" />
                <path d="M8 11.5v-6M5.2 7.8 8 5l2.8 2.8" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              <span>
                <strong>Update available</strong>
                <small>{updateText}</small>
              </span>
            </NavLink>
          )}
          <LookButton />
          <div style={{ marginTop: 8 }}>{info?.name || "Station"}</div>
          <div>
            <span className={live ? "dot live" : "dot"} style={{ background: live ? "var(--ok)" : "var(--bad)" }} />
            {live ? "Live" : "Reconnecting"}
            {info?.demo ? " · demo data" : ""}
          </div>
          {battery != null && (
            <div title="Station radio battery, worked out from its voltage. A guide only; reads high while charging."
              style={{ color: battery < 20 ? "var(--bad)" : undefined }}>
              Radio battery {battery}%
            </div>
          )}
          <div>
            v{info?.version || ""}
          </div>
          {me?.user && (
            <div className="row" style={{ marginTop: 6 }}>
              <span className="ell" title={me.user.role}>{me.user.username}</span>
              {me.accounts_on && <button className="small" onClick={() => signOut()}>Sign out</button>}
            </div>
          )}
        </div>
      </nav>
      <main className={full ? "main full" : "main"}>
        <HealthBanner />
        <Routes>
          <Route path="/" element={<LiveMap />} />
          <Route path="/packets" element={<Packets />} />
          <Route path="/nodes" element={<Nodes />} />
          <Route path="/channels" element={<Channels />} />
          <Route path="/fleet" element={<Fleet />} />
          <Route path="/linked" element={<Linked />} />
          <Route path="/observers" element={<Observers />} />
          <Route path="/coverage" element={<Coverage />} />
          <Route path="/field" element={<Field />} />
          <Route path="/reach" element={<Reach />} />
          <Route path="/doctor" element={<Doctor />} />
          <Route path="/links" element={<Links />} />
          <Route path="/analytics" element={<Analytics />} />
          <Route path="/alerts" element={<Alerts />} />
          <Route path="/station" element={<Station />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<div className="empty">That page doesn't exist.</div>} />
        </Routes>
      </main>
      {wizard && <SetupWizard onClose={() => setWizard(false)} />}
    </div>
  );
}
