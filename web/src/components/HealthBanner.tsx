import { useState } from "react";
import { NavLink } from "react-router-dom";
import { useApi } from "../api";

type Issue = {
  key: string;
  level: "bad" | "warn" | "info";
  title: string;
  detail: string;
  action: string | null;
  action_label: string | null;
};

const HIDDEN = "notoryx-ops-hidden-issues";

function hidden(): Record<string, string> {
  try {
    return JSON.parse(sessionStorage.getItem(HIDDEN) || "{}");
  } catch {
    return {};
  }
}

/** One line per problem at the top of every page, with what to do about it. Hidden for this session when
 * dismissed, and back if the problem changes (for example the radio has been away longer). */
export default function HealthBanner() {
  const { data } = useApi<{ issues: Issue[] }>("/api/station/selfcheck", 30000);
  const [gone, setGone] = useState<Record<string, string>>(hidden);
  const issues = (data?.issues || []).filter((i) => gone[i.key] !== i.title);
  if (!issues.length) return null;
  const hide = (i: Issue) => {
    const next = { ...gone, [i.key]: i.title };
    sessionStorage.setItem(HIDDEN, JSON.stringify(next));
    setGone(next);
  };
  return (
    <div className="health" role="status" aria-live="polite">
      {issues.map((i) => (
        <div key={i.key} className={`health-row ${i.level}`}>
          <span className="health-dot" aria-hidden="true" />
          <div className="health-text">
            <strong>{i.title}</strong>
            {i.detail && <span>{i.detail}</span>}
          </div>
          {i.action && (
            <NavLink to={i.action} className="health-act">
              {i.action_label || "Open"}
            </NavLink>
          )}
          <button className="health-x" aria-label={`Hide: ${i.title}`} title="Hide until it changes" onClick={() => hide(i)}>
            ×
          </button>
        </div>
      ))}
    </div>
  );
}
