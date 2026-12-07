import type { UseQueryResult } from "@tanstack/react-query";
import { type Control, type JobRun, type SystemStatus, useControl, useJobRuns, useSystemStatus } from "../api/control";
import { formatDateTime } from "../lib/format";
import { ErrorAlert } from "./fields";

function WorkerBanner({ worker }: { worker: SystemStatus["worker"] }) {
  if (!worker.stale) return null;
  const since = worker.last_tick_at ? `since ${formatDateTime(worker.last_tick_at)}` : "yet";
  return (
    <p role="alert" className="alert alert-warn">
      The worker hasn't checked in {since}. Mailbox sync and sending stop until it runs again.
    </p>
  );
}

const GATE_NOTE = "Live sending also needs the Settings gate complete.";

function sendingFigures({ data, isError }: UseQueryResult<Control>): { value: string; note: string } {
  if (data) {
    return { value: data.global_pause ? "Paused" : "Not paused", note: data.global_pause_reason ?? GATE_NOTE };
  }
  if (isError) return { value: "Unknown", note: "Couldn't load the pause state." };
  return { value: "…", note: GATE_NOTE };
}

function SendingCard({ control }: { control: UseQueryResult<Control> }) {
  const { value, note } = sendingFigures(control);
  return (
    <article className="card">
      <h2 className="card-label">Sending</h2>
      <p className="card-value">{value}</p>
      <p className="card-note">{note}</p>
    </article>
  );
}

function jobResult(job: JobRun): string {
  if (job.last_ok === null) return "\u2014";
  return job.last_ok ? "OK" : "Failed";
}

function JobsPanel({ jobs }: { jobs: JobRun[] }) {
  return (
    <section className="panel" aria-labelledby="jobs-title">
      <h2 id="jobs-title" className="panel-title">
        Worker jobs
      </h2>
      <table className="table" aria-label="Worker jobs">
        <thead>
          <tr>
            <th scope="col">Job</th>
            <th scope="col">Last run</th>
            <th scope="col">Result</th>
            <th scope="col">Error</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => {
            const lastRun = job.last_finished_at ?? job.last_started_at;
            return (
              <tr key={job.name} className={job.last_ok === false ? "alert-warn" : undefined}>
                <td className="mono">{job.name}</td>
                <td>{lastRun ? formatDateTime(lastRun) : "Never"}</td>
                <td>{jobResult(job)}</td>
                <td>{job.last_error ?? ""}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

export function OverviewPage() {
  const status = useSystemStatus();
  const control = useControl();
  const jobs = useJobRuns();
  const worker = status.data?.worker;

  return (
    <section aria-labelledby="overview-title" className="stack">
      <h1 id="overview-title" className="page-title">
        Overview
      </h1>
      {status.isError && (
        <p role="alert" className="alert alert-danger">
          Couldn't load system status: {status.error.message}
        </p>
      )}
      {worker && <WorkerBanner worker={worker} />}
      <div className="cards">
        <article className="card">
          <h2 className="card-label">Worker</h2>
          <p className="card-value">{worker ? (worker.stale ? "Not running" : "Running") : "…"}</p>
          <p className="card-note">
            {worker?.last_tick_at ? `Last check ${formatDateTime(worker.last_tick_at)}` : "No check-in recorded"}
          </p>
        </article>
        <SendingCard control={control} />
        <article className="card">
          <h2 className="card-label">Version</h2>
          <p className="card-value mono">{status.data?.version ?? "…"}</p>
        </article>
      </div>
      <ErrorAlert error={jobs.error} />
      {jobs.data && !jobs.error && <JobsPanel jobs={jobs.data} />}
    </section>
  );
}
