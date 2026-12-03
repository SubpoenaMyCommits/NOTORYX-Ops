import { useEffect, useMemo, useRef, useState } from "react";
import { GeoJSONSource, Map as MlMap } from "maplibre-gl";
import MapView, { fitTo, onGlobe } from "../components/MapView";
import { useApi } from "../api";
import "./doctor.css";
import { currentTheme, nodeColor, onTheme } from "../themes";

type GNode = { id: string; name: string; kind: string; lat: number | null; lon: number | null; degree: number };
type GLink = { a: string; b: string; count: number; snr: number | null; quality: string; source: string };
type Spof = { id: string; name: string; cuts_off: number; cut_off: { id: string; name: string }[] };
type Graph = { hours: number; nodes: GNode[]; links: GLink[]; single_points: Spof[]; summary: Record<string, number> };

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
    setSrc(m, "lk-lines", lines);
    setSrc(m, "lk-nodes", pts);
    if (!m.getLayer("lk-lines")) {
      m.addLayer({ id: "lk-lines", type: "line", source: "lk-lines", layout: { "line-cap": "round" },
        paint: { "line-color": ["get", "color"], "line-width": ["get", "width"], "line-opacity": ["get", "op"] } });
      m.addLayer({ id: "lk-nodes", type: "circle", source: "lk-nodes",
        paint: { "circle-radius": ["get", "r"], "circle-color": ["get", "color"], "circle-stroke-color": ["get", "ring"],
          "circle-stroke-width": ["get", "rw"], "circle-opacity": ["get", "op"], "circle-stroke-opacity": ["get", "op"] } });
      m.addLayer({ id: "lk-labels", type: "symbol", source: "lk-nodes", minzoom: 10,
        layout: { "text-field": ["get", "name"], "text-size": 11, "text-offset": [0, 1.3], "text-anchor": "top" },
        paint: { "text-color": t.map.label, "text-halo-color": t.map.halo, "text-halo-width": 1.2 } });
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
  }, [g, pos, focus, show]);

  const s = g?.summary;
  const counts = Object.fromEntries(QUALITY.map((q) => [q, (g?.links || []).filter((l) => l.quality === q).length]));
  const unplaced = (g?.nodes || []).filter((n) => !pos[n.id] && n.kind !== "observer").length;

  return (
    <div className="mapwrap">
      <MapView onRetheme={draw} onReady={(m) => ((map.current = m), draw(m))} />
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
        {unplaced > 0 && <div className="small faint" style={{ marginTop: 8 }}>{unplaced} linked nodes have no position, so they aren't drawn.</div>}
      </div>
    </div>
  );
}
