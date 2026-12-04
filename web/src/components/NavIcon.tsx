/** Small line icons for the sidebar. Drawn in the text colour, so they follow every look. */
const PATHS: Record<string, string> = {
  "/": "M3 6.5 9 4l6 2.5L21 4v13.5L15 20l-6-2.5L3 20zM9 4v13.5M15 6.5V20",
  "/packets": "M4 6h16M4 12h16M4 18h10M18 16l3 2-3 2",
  "/nodes": "M12 5a2 2 0 1 0 0-.01M5 18a2 2 0 1 0 0-.01M19 18a2 2 0 1 0 0-.01M12 7v4M12 11l-6 5M12 11l6 5",
  "/channels": "M4 5h16v11H9l-5 4z",
  "/doctor": "M3 12h4l2-5 4 10 2-5h6",
  "/links": "M6 7a2 2 0 1 0 0-.01M18 7a2 2 0 1 0 0-.01M12 18a2 2 0 1 0 0-.01M8 7h8M7 9l4 7M17 9l-4 7",
  "/observers": "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  "/coverage": "M12 20v-8M8.5 8.5a5 5 0 0 1 7 0M5.5 5.5a9 9 0 0 1 13 0M12 12a.5.5 0 1 0 0-.01",
  "/analytics": "M4 20V10M10 20V4M16 20v-7M21 20H3",
  "/reach": "M12 12a1 1 0 1 0 0-.01M12 7a5 5 0 1 0 5 5M12 3a9 9 0 1 0 9 9M12 12l7-7",
  "/field": "M12 21s-6-5.5-6-10a6 6 0 0 1 12 0c0 4.5-6 10-6 10zM12 9a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
  "/planner": "M4 20l5-9 3 5 2-3 6 7zM16 4v5M13.5 6.5h5",
  "/fleet": "M12 3v6M8 5.5a5.5 5.5 0 0 1 8 0M6 21l6-12 6 12M8.5 16h7",
  "/linked": "M9 7H7a5 5 0 0 0 0 10h2M15 7h2a5 5 0 0 1 0 10h-2M8 12h8",
  "/alerts": "M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0",
  "/station": "M4 5h16v6H4zM4 13h16v6H4zM7.5 8h.01M7.5 16h.01",
  "/kiosk": "M3 5h18v11H3zM9 20h6M12 16v4",
  "/settings": "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
};

export default function NavIcon({ to }: { to: string }) {
  const d = PATHS[to];
  if (!d) return <span className="navicon" aria-hidden="true" />;
  return (
    <svg className="navicon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}
