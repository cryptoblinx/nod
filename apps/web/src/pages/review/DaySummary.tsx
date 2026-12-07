import type { DaySummary as DaySummaryData } from "../../api/review";

/** Autonomous mode: what the system did on its own today. The sample below it is what the owner spot-checks. */
export function DaySummary({ summary }: { summary: DaySummaryData }) {
  const stats = [
    ["Sent", summary.sent],
    ["Replies", summary.replies],
    ["Bounces", summary.bounces],
  ] as const;
  return (
    <section aria-label="Day summary" className="day-summary">
      <dl className="stats">
        {stats.map(([label, value]) => (
          <div key={label} className="stat">
            <dt className="card-label">{label}</dt>
            <dd className="card-value">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
