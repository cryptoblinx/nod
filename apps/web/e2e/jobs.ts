import { execFileSync } from "node:child_process";

const JOB_TIMEOUT_MS = 60_000;

/** Runs one worker job once through the CLI and returns the counts it prints as JSON. */
export function runJob(name: string): Record<string, number> {
  const output = execFileSync("uv", ["run", "--project", "../api", "nod", "run-job", name], {
    env: process.env,
    encoding: "utf8",
    timeout: JOB_TIMEOUT_MS,
  });
  return JSON.parse(output.trim().split("\n").pop() ?? "") as Record<string, number>;
}
