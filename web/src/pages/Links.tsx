import { useEffect, useMemo, useRef, useState } from "react";
import { GeoJSONSource, Map as MlMap, MapMouseEvent } from "maplibre-gl";
import MapView, { fitTo, onGlobe } from "../components/MapView";
import { api, useApi } from "../api";
import { fmtDistance, nearestRadius, radiusChoices, useUnits } from "../units";
import "./doctor.css";
import { currentTheme, nodeColor, onTheme } from "../themes";

type GNode = { id: string; name: string; kind: string; lat: number | null; lon: number | null; degree: number };
type GLink = { a: string; b: string; count: number; snr: number | null; quality: string; source: string };
type Spof = { id: string; name: string; cuts_off: number; cut_off: { id: string; name: string }[] };
type Graph = { hours: number; nodes: GNode[]; links: GLink[]; single_points: Spof[]; summary: Record<string, number> };

type WhatIf = {
  links: { id: string; name: string }[];
  single_points_before: number;
  single_points_after: number;
  at_risk_before: number;
  at_risk_after: number;
  points: { id: string; name: string; before: number; after: number; status: "fixed" | "better" | "same" }[];
  gained: { id: string; name: string; safe: boolean }[];
  gained_total: number;
  newly_reachable: { id: string; name: string }[];
  newly_reachable_total: number;
};
/** Kinds that pass traffic on, so a new repeater could lean on them. */
const RELAYS = new Set(["repeater", "room", "observer"]);

function metres(a: [number, number], b: [number, number]): number {
  const rad = Math.PI / 180;
  const dLat = (b[1] - a[1]) * rad;
  const dLon = (b[0] - a[0]) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 6371000 * Math.asin(Math.sqrt(h));
}

function ring(c: [number, number], km: number): [number, number][] {
  const out: [number, number][] = [];
  const dLat = km / 110.574;
  const dLon = km / (111.32 * Math.max(0.05, Math.cos((c[1] * Math.PI) / 180)));
  for (let i = 0; i <= 64; i++) {
    const a = (i / 64) * 2 * Math.PI;
    out.push([c[0] + dLon * Math.cos(a), c[1] + dLat * Math.sin(a)]);
  }
  return out;
}

const WINDOWS: [number, string][] = [[6, "6 h"], [24, "Day"], [168, "Week"]];
const QUALITY = ["strong", "good", "fair", "weak", "unknown"] as const;
const QLABEL: Record<string, string> = { strong: "Strong (5 dB+)", good: "Good", fair: "Fair", weak: "Weak (below -8 dB)", unknown: "No signal report" };

function qualityColors(): Record<string, string> {
  const t = currentTheme();
  return { strong: t.snr[0], good: t.snr[1], fair: t.snr[3], weak: t.snr[4], unknown: t.ui.text3 };
}

function setSrc(m: MlMap, id: string, d: any) {
  const s = m.getSource(id) as GeoJSONSource | undefined;
  if (s) s.setData(d);
  else m.addSource(id, { type: "geojson", data: d });
}

/** Who hears whom: every link on the map, coloured by signal, and the nodes the mesh can't do without. */
export default function Links() {
  const [hours, setHours] = useState(24);
  const [focus, setFocus] = useState<string | null>(null);
  const [show, setShow] = useState<Record<string, boolean>>({ strong: true, good: true, fair: true, weak: true, unknown: true });
  const { data: g, error } = useApi<Graph>(`/api/netgraph?hours=${hours}`, 60000);
  const { data: st } = useApi<any>("/api/station", 60000);
  const units = useUnits();
  const choices = radiusChoices(units, "small");
  const [planning, setPlanning] = useState(false);
  const [spot, setSpot] = useState<[number, number] | null>(null);
  const [km, setKm] = useState(10);
  const [skip, setSkip] = useState<Record<string, boolean>>({});
  const [wi, setWi] = useState<WhatIf | null>(null);
  const [wiErr, setWiErr] = useState<string | null>(null);
  const planRef = useRef(false);
  planRef.current = planning;
  const map = useRef<MlMap | null>(null);
  const fitted = useRef(false);
  const [, setLook] = useState(0);
  useEffect(() => onTheme(() => setLook((x) => x + 1)), []);

  const station: [number, number] | null = st?.radio?.lat && st?.radio?.lon ? [st.radio.lon, st.radio.lat] : null;
  const pos = useMemo(() => {
    const p: Record<string, [number, number]> = {};
    for (const n of g?.nodes || []) {
      if (n.lat != null && n.lon != null && onGlobe([n.lon, n.lat])) p[n.id] = [n.lon, n.lat];
      else if (n.kind === "observer" && station) p[n.id] = station;
    }
    return p;
  }, [g, station?.[0], station?.[1]]);
  const range = nearestRadius(km, choices);
  const inRange = useMemo(() => {
    if (!spot || !g) return [];
    return g.nodes
      .filter((n) => RELAYS.has(n.kind) && pos[n.id])
      .map((n) => ({ id: n.id, name: n.name, m: metres(spot, pos[n.id]) }))
      .filter((n) => n.m <= range * 1000)
      .sort((a, b) => a.m - b.m)
      .slice(0, 40);
  }, [g, pos, spot?.[0], spot?.[1], range]);
  const chosen = planning ? inRange.filter((n) => !skip[n.id]) : [];
  const chosenKey = chosen.map((n) => n.id).join(",");

  useEffect(() => {
    if (!planning || !spot) return setWi(null);
    let stale = false;
    setWiErr(null);
    api<WhatIf>(`/api/netgraph/whatif?hours=${hours}&links=${encodeURIComponent(chosenKey)}`)
      .then((r) => !stale && setWi(r))
      .catch((e) => !stale && setWiErr(e.message));
    return () => {
      stale = true;
    };
  }, [planning, spot?.[0], spot?.[1], chosenKey, hours]);

  function stopPlanning() {
    setPlanning(false);
    setSpot(null);
    setSkip({});
    setWi(null);
  }

  const spofIds = new Set((g?.single_points || []).map((s) => s.id));
  const focused = g?.single_points.find((s) => s.id === focus) || null;
  const cutIds = new Set(focused?.cut_off.map((c) => c.id) || []);

  function draw(m: MlMap) {
    if (!g) return;
    const t = currentTheme();
    const qcolor = qualityColors();
    const lines = {
      type: "FeatureCollection",
      features: g.links
        .filter((l) => pos[l.a] && pos[l.b] && show[l.quality])
        .map((l) => ({
          type: "Feature",
          geometry: { type: "LineString", coordinates: [pos[l.a], pos[l.b]] },
          properties: {
            color: qcolor[l.quality],
            width: Math.min(6, 1.2 + Math.log2(1 + l.count) * 0.7),
            op: focus ? (l.a === focus || l.b === focus || cutIds.has(l.a) || cutIds.has(l.b) ? 1 : 0.12) : 0.85,
          },
        })),
    };
    const pts = {
      type: "FeatureCollection",
      features: g.nodes.filter((n) => pos[n.id]).map((n) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: pos[n.id] },
        properties: {
          name: n.name,
          color: n.kind === "observer" ? t.ui.accent : nodeColor(n.kind),
          r: n.kind === "observer" ? 8 : 4 + Math.min(6, n.degree),
          ring: spofIds.has(n.id) ? t.ui.bad : cutIds.has(n.id) ? t.ui.warn : t.ui.bg,
          rw: spofIds.has(n.id) || cutIds.has(n.id) ? 3 : 1.5,
          op: focus ? (n.id === focus || cutIds.has(n.id) ? 1 : 0.3) : 1,
        },
      })),
    };
    const plan = {
      type: "FeatureCollection",
      features: !planning || !spot ? [] : [
        { type: "Feature", geometry: { type: "LineString", coordinates: ring(spot, range) }, properties: { kind: "range" } },
        ...chosen.map((n) => ({ type: "Feature", geometry: { type: "LineString", coordinates: [spot, pos[n.id]] }, properties: { kind: "link" } })),
        { type: "Feature", geometry: { type: "Point", coordinates: spot }, properties: { kind: "spot", name: "New repeater" } },
      ],
    };
    setSrc(m, "lk-lines", lines);
    setSrc(m, "lk-nodes", pts);
    setSrc(m, "lk-plan", plan);
    if (!m.getLayer("lk-lines")) {
      m.addLayer({ id: "lk-lines", type: "line", source: "lk-lines", layout: { "line-cap": "round" },
        paint: { "line-color": ["get", "color"], "line-width": ["get", "width"], "line-opacity": ["get", "op"] } });
      m.addLayer({ id: "lk-nodes", type: "circle", source: "lk-nodes",
        paint: { "circle-radius": ["get", "r"], "circle-color": ["get", "color"], "circle-stroke-color": ["get", "ring"],
          "circle-stroke-width": ["get", "rw"], "circle-opacity": ["get", "op"], "circle-stroke-opacity": ["get", "op"] } });
      m.addLayer({ id: "lk-labels", type: "symbol", source: "lk-nodes", minzoom: 10,
        layout: { "text-field": ["get", "name"], "text-font": ["Noto Sans Regular"], "text-size": 11, "text-offset": [0, 1.3], "text-anchor": "top" },
        paint: { "text-color": t.map.label, "text-halo-color": t.map.halo, "text-halo-width": 1.2 } });
    }
    if (!m.getLayer("lk-plan-lines")) {
      m.addLayer({ id: "lk-plan-lines", type: "line", source: "lk-plan", filter: ["==", ["geometry-type"], "LineString"],
        layout: { "line-cap": "round" },
        paint: { "line-color": t.ui.accent, "line-width": ["match", ["get", "kind"], "range", 1.2, 2.5],
          "line-opacity": ["match", ["get", "kind"], "range", 0.6, 0.95], "line-dasharray": [2, 2] } });
      m.addLayer({ id: "lk-plan-spot", type: "circle", source: "lk-plan", filter: ["==", ["geometry-type"], "Point"],
        paint: { "circle-radius": 9, "circle-color": t.ui.accent, "circle-stroke-color": t.ui.bg, "circle-stroke-width": 3 } });
      m.addLayer({ id: "lk-plan-label", type: "symbol", source: "lk-plan", filter: ["==", ["geometry-type"], "Point"],
        layout: { "text-field": ["get", "name"], "text-font": ["Noto Sans Regular"], "text-size": 12, "text-offset": [0, 1.4], "text-anchor": "top" },
        paint: { "text-color": t.map.label, "text-halo-color": t.map.halo, "text-halo-width": 1.4 } });
    } else {
      m.setPaintProperty("lk-plan-lines", "line-color", t.ui.accent);
      m.setPaintProperty("lk-plan-spot", "circle-color", t.ui.accent);
    }
    const all = Object.values(pos);
    if (!fitted.current && all.length > 1) {
      fitted.current = true;
      fitTo(m, all, { top: 60, bottom: 60, left: 60, right: 380 });
    }
  }

  useEffect(() => {
    if (map.current) draw(map.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [g, pos, focus, show, planning, spot, range, chosenKey]);

  useEffect(() => {
    const m = map.current;
    if (m) m.getCanvas().style.cursor = planning ? "crosshair" : "";
  }, [planning]);

  function ready(m: MlMap) {
    map.current = m;
    m.on("click", (e: MapMouseEvent) => {
      if (!planRef.current) return;
      setSkip({});
      setSpot([+e.lngLat.lng.toFixed(6), +e.lngLat.lat.toFixed(6)]);
    });
    draw(m);
  }

  const s = g?.summary;
  const counts = Object.fromEntries(QUALITY.map((q) => [q, (g?.links || []).filter((l) => l.quality === q).length]));
  const unplaced = (g?.nodes || []).filter((n) => !pos[n.id] && n.kind !== "observer").length;

  return (
    <div className="mapwrap">
      <MapView onRetheme={draw} onReady={ready} />
      <div className="overlay lk-panel">
        <div className="row">
          <strong style={{ fontSize: 15 }}>Link map</strong>
          <span style={{ flex: 1 }} />
          <div className="seg" role="radiogroup" aria-label="Time window">
            {WINDOWS.map(([h, l]) => (
              <button key={h} role="radio" aria-checked={hours === h} className={hours === h ? "on" : ""}
                onClick={() => (setHours(h), setFocus(null))}>{l}</button>
            ))}
          </div>
        </div>
        {error && <div className="err">{error}</div>}
        {!g && !error && <div className="small muted">Mapping links…</div>}
        {s && (
          <div className="doc-stats compact">
            <div><strong>{s.reachable}</strong><span>reachable</span></div>
            <div><strong>{s.links}</strong><span>links</span></div>
            <div><strong className={s.weak_links ? "t-warn" : ""}>{s.weak_links}</strong><span>weak</span></div>
            <div><strong className={s.single_points ? "t-bad" : ""}>{s.single_points}</strong><span>critical</span></div>
          </div>
        )}
        <div className="lk-legend" role="group" aria-label="Show links by quality">
          {QUALITY.map((q) => (
            <label key={q} className="lk-key">
              <input type="checkbox" checked={show[q]} onChange={(e) => setShow({ ...show, [q]: e.target.checked })} />
              <span className="lk-swatch" style={{ background: qualityColors()[q] }} aria-hidden="true" />
              {QLABEL[q]} <span className="faint">{counts[q]}</span>
            </label>
          ))}
        </div>
        <div className="flabel" style={{ marginTop: 10 }}>Single points of failure</div>
        {g && g.single_points.length === 0 && (
          <div className="small muted">None. Every node the station hears has another way in.</div>
        )}
        <div className="lk-spofs">
          {g?.single_points.map((p) => (
            <button key={p.id} className={`lk-spof${focus === p.id ? " on" : ""}`} aria-pressed={focus === p.id}
              onClick={() => setFocus(focus === p.id ? null : p.id)}>
              <strong>{p.name}</strong>
              <span>cuts off {p.cuts_off} node{p.cuts_off !== 1 ? "s" : ""}</span>
            </button>
          ))}
        </div>
        {focused && (
          <div className="small" style={{ marginTop: 6 }}>
            Without <strong>{focused.name}</strong>, these lose their only path to the station:{" "}
            <span className="muted">{focused.cut_off.map((c) => c.name).join(", ")}</span>
          </div>
        )}
        <div className="flabel" style={{ marginTop: 12 }}>What if I add a repeater?</div>
        {!planning && (
          <>
            <div className="small muted">Try a spot for a new repeater and see who would gain a backup route. Nothing is saved or sent.</div>
            <button style={{ marginTop: 6 }} onClick={() => (setFocus(null), setPlanning(true))}>Plan a repeater</button>
          </>
        )}
        {planning && (
          <div className="lk-plan">
            <div className="row">
              <span className="small muted">Hears repeaters within</span>
              <select aria-label="Range of the new repeater" value={range} onChange={(e) => setKm(Number(e.target.value))}>
                {choices.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
              <span style={{ flex: 1 }} />
              <button onClick={stopPlanning}>Done</button>
            </div>
            {!spot && <div className="note" role="status">Click the map where the repeater would go.</div>}
            {spot && inRange.length === 0 && (
              <div className="small muted">No repeater with a known position is in range of that spot. Try a wider range or another spot.</div>
            )}
            {spot && inRange.length > 0 && (
              <>
                <div className="small muted" style={{ marginTop: 6 }}>It would link to these. Untick any it could not really hear.</div>
                <div className="lk-plan-links" role="group" aria-label="Links the new repeater would have">
                  {inRange.map((n) => (
                    <label key={n.id} className="lk-key">
                      <input type="checkbox" checked={!skip[n.id]} onChange={(e) => setSkip({ ...skip, [n.id]: !e.target.checked })} />
                      {n.name} <span className="faint">{fmtDistance(n.m, units)}</span>
                    </label>
                  ))}
                </div>
              </>
            )}
            {wiErr && <div className="err">{wiErr}</div>}
            {spot && wi && (
              <div className="lk-result" role="status" aria-live="polite">
                <div className="doc-stats compact two">
                  <div><strong className={wi.single_points_after < wi.single_points_before ? "t-ok" : ""}>
                    {wi.single_points_before} → {wi.single_points_after}</strong><span>single points of failure</span></div>
                  <div><strong className={wi.at_risk_after < wi.at_risk_before ? "t-ok" : ""}>
                    {wi.at_risk_before} → {wi.at_risk_after}</strong><span>nodes with one way in</span></div>
                </div>
                {wi.links.length < 2 && wi.newly_reachable_total === 0 && (
                  <div className="small muted">A repeater that hears fewer than two others can't give anyone a second route.</div>
                )}
                {wi.links.length >= 2 && wi.gained_total === 0 && wi.newly_reachable_total === 0 && (
                  <div className="small muted">No change from this spot. To help, it has to hear a repeater on each side of a single point of failure.</div>
                )}
                {wi.gained_total > 0 && (
                  <div className="small">
                    <strong>{wi.gained_total} node{wi.gained_total !== 1 ? "s" : ""} gain a backup route:</strong>{" "}
                    <span className="muted">{wi.gained.map((x) => x.name).join(", ")}{wi.gained_total > wi.gained.length ? " and more" : ""}</span>
                  </div>
                )}
                {wi.newly_reachable_total > 0 && (
                  <div className="small">
                    <strong>{wi.newly_reachable_total} node{wi.newly_reachable_total !== 1 ? "s" : ""} would come into reach:</strong>{" "}
                    <span className="muted">{wi.newly_reachable.map((x) => x.name).join(", ")}</span>
                  </div>
                )}
                {wi.points.filter((p) => p.status !== "same").map((p) => (
                  <div key={p.id} className="small">
                    {p.status === "fixed"
                      ? <><strong>{p.name}</strong> stops being a single point of failure.</>
                      : <><strong>{p.name}</strong> would cut off {p.after} instead of {p.before}.</>}
                  </div>
                ))}
                <div className="small faint">
                  This assumes the new repeater hears every ticked repeater both ways. Check the spot with Coverage before you climb anything.
                </div>
              </div>
            )}
          </div>
        )}
        {unplaced > 0 && <div className="small faint" style={{ marginTop: 8 }}>{unplaced} linked nodes have no position, so they aren't drawn.</div>}
      </div>
    </div>
  );
}
