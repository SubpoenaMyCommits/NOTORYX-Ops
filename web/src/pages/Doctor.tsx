import { Link } from "react-router-dom";
import { ago, useApi } from "../api";
import "./doctor.css";

type Check = {
  id: string;
  title: string;
  score: number | null;
  status: "ok" | "warn" | "bad" | "nodata";
  summary: string;
  advice: string;
  findings: { text: string; key?: string }[];
};
type Report = {
  score: number | null;
  grade: string | null;
  window_hours: number;
  checked_at: number;
  checks: Check[];
  fix_first: { id: string; title: string; advice: string }[];
  graph: { nodes: number; links: number; weak_links: number; single_points: number; observers: number; reachable: number };
};

const ICON: Record<string, string> = { ok: "✓", warn: "!", bad: "✕", nodata: "…" };
const WORD: Record<string, string> = { ok: "Healthy", warn: "Worth a look", bad: "Fix this", nodata: "Not enough data" };
const MORE: Record<string, [string, string]> = {
  spof: ["/links", "Open the link map"],
  links: ["/links", "Open the link map"],
  fleet: ["/fleet", "Open My fleet"],
  batteries: ["/fleet", "Open My fleet"],
  clocks: ["/fleet", "Open My fleet"],
  prefixes: ["/analytics", "Prefix use"],
  chatty: ["/nodes", "Nodes"],
};

function verdict(grade: string | null): string {
  switch (grade) {
    case "A": return "Your mesh is in great shape.";
    case "B": return "Healthy, with a couple of things to tidy.";
    case "C": return "Working, but a few problems are costing you range and airtime.";
    case "D": return "Several problems are holding the mesh back.";
    case "F": return "The mesh needs attention.";
    default: return "Listening. A grade appears once the station has heard enough traffic.";
  }
}

/** Big round score, drawn as a ring that fills to the score. */
function Ring({ score, grade }: { score: number | null; grade: string | null }) {
  const r = 54;
  const c = 2 * Math.PI * r;
  const frac = score == null ? 0 : score / 100;
  const tone = score == null ? "var(--text-3)" : score >= 85 ? "var(--ok)" : score >= 60 ? "var(--warn)" : "var(--bad)";
  return (
    <svg className="doc-ring" viewBox="0 0 140 140" role="img" aria-label={grade ? `Grade ${grade}, ${score} out of 100` : "No grade yet"}>
      <defs>
        <linearGradient id="doc-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor={tone} />
          <stop offset="1" stopColor="var(--accent)" />
        </linearGradient>
      </defs>
      <circle cx="70" cy="70" r={r} fill="none" stroke="var(--line)" strokeWidth="12" />
      <circle cx="70" cy="70" r={r} fill="none" stroke="url(#doc-grad)" strokeWidth="12" strokeLinecap="round"
        strokeDasharray={`${c * frac} ${c}`} transform="rotate(-90 70 70)" className="doc-ring-fill" />
      <text x="70" y="72" textAnchor="middle" className="doc-grade" fill={tone}>{grade || "–"}</text>
      <text x="70" y="98" textAnchor="middle" className="doc-score">{score == null ? "listening" : `${score} / 100`}</text>
    </svg>
  );
}

export default function Doctor() {
  const { data: r, error, reload } = useApi<Report>("/api/doctor", 5 * 60 * 1000);
  if (error) return <div className="err">{error}</div>;
  if (!r) return <div className="empty loading">Examining the mesh…</div>;
  const g = r.graph;
  return (
    <>
      <div className="top">
        <h1>Mesh Doctor</h1>
        <span className="muted">Last {r.window_hours} hours · checked {ago(r.checked_at)}</span>
        <span style={{ flex: 1 }} />
        <button onClick={reload}>Check again</button>
      </div>

      <div className="doc-hero card">
        <Ring score={r.score} grade={r.grade} />
        <div className="doc-hero-text">
          <h2 className="doc-verdict">{verdict(r.grade)}</h2>
          <div className="doc-stats">
            <div><strong>{g.reachable}</strong><span>nodes reachable</span></div>
            <div><strong>{g.links}</strong><span>links</span></div>
            <div><strong className={g.weak_links ? "t-warn" : ""}>{g.weak_links}</strong><span>weak links</span></div>
            <div><strong className={g.single_points ? "t-bad" : ""}>{g.single_points}</strong><span>single points of failure</span></div>
          </div>
          {r.fix_first.length > 0 && (
            <div className="doc-fix">
              <div className="flabel">Fix these first</div>
              <ol>
                {r.fix_first.map((f) => (
                  <li key={f.id}><a href={`#doc-${f.id}`}>{f.title}</a>: {f.advice}</li>
                ))}
              </ol>
            </div>
          )}
        </div>
      </div>

      <div className="doc-grid">
        {r.checks.map((c) => (
          <section key={c.id} id={`doc-${c.id}`} className={`card doc-check ${c.status}`} aria-labelledby={`doc-h-${c.id}`}>
            <div className="doc-check-head">
              <span className={`doc-badge ${c.status}`} aria-hidden="true">{ICON[c.status]}</span>
              <h2 id={`doc-h-${c.id}`}>{c.title}</h2>
              <span style={{ flex: 1 }} />
              <span className={`pill ${c.status === "nodata" ? "plain" : c.status}`}>{WORD[c.status]}</span>
            </div>
            {c.score != null && (
              <div className="doc-bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={c.score} aria-label={`${c.title} score`}>
                <div style={{ width: `${c.score}%` }} />
              </div>
            )}
            <p className="doc-summary">{c.summary}</p>
            {c.findings.length > 0 && (
              <ul className="doc-findings">
                {c.findings.map((f, i) => <li key={i}>{f.text}</li>)}
              </ul>
            )}
            {c.advice && <p className="doc-advice"><strong>What to do:</strong> {c.advice}</p>}
            {MORE[c.id] && c.status !== "ok" && (
              <Link className="health-act" to={MORE[c.id][0]}>{MORE[c.id][1]}</Link>
            )}
          </section>
        ))}
      </div>
      <div className="small faint" style={{ marginTop: 4 }}>
        The grade weighs what this station heard and what your fleet reported. Checks without enough data don't count
        against you. Nothing leaves the station to work this out.
      </div>
    </>
  );
}
