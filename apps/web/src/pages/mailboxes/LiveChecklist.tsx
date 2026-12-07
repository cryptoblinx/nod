import { type LiveCheck, useLiveCheck } from "../../api/mailboxes";
import { ErrorAlert } from "../fields";

const MARKS: Record<LiveCheck["status"], { mark: string; label: string }> = {
  ok: { mark: "✔", label: "Ready" },
  warning: { mark: "!", label: "Test addresses only" },
  missing: { mark: "✘", label: "Missing" },
};

/** Every piece live needs for this mailbox at once, before the mode is changed. */
export function LiveChecklist({ mailboxId }: { mailboxId: number }) {
  const checks = useLiveCheck(mailboxId);
  const missing = checks.data?.filter((check) => check.status === "missing").length ?? 0;
  return (
    <section className="stack-form" aria-label="What live needs">
      <h4 className="card-label">What live needs</h4>
      <ErrorAlert error={checks.error} />
      {checks.data && (
        <>
          <ul className="checklist">
            {checks.data.map((check) => (
              <li key={check.code} className={`check-${check.status}`}>
                <span className="check-mark" role="img" aria-label={MARKS[check.status].label}>
                  {MARKS[check.status].mark}
                </span>{" "}
                {check.text}
              </li>
            ))}
          </ul>
          <p className="panel-note">
            {missing === 0
              ? "Nothing is missing."
              : `${missing} missing: fix ${missing === 1 ? "it" : "them"} before switching to live.`}
          </p>
        </>
      )}
    </section>
  );
}
