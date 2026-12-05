import React from "react";
import "./learner-core.js";

// Learner tab (display only): the Polymarket Scanner's own paper learning bot.
// All rendering lives in learner-core.js (shared byte-for-byte with the Kalshi Scanner); it reads the Learning Bot's public data.json
// and filters to the polymarket_scanner feed. It changes no pick, gate, ranking or schedule.
export default function LearnerTab(): React.ReactElement {
  const ref = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    const el = ref.current;
    const L = (window as any).LearnerTab;
    if (!el || !L) return;
    const h = L.mount(el, { feed: "polymarket_scanner", theme: "poly" });
    return () => { if (h && h.destroy) h.destroy(); };
  }, []);
  return <div ref={ref} data-learner-tab="1" />;
}
