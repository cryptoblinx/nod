import { useState } from "react";
import { useControl, usePause, useResume } from "../api/control";
import { FocusButton } from "./FocusButton";
import { type FocusRequest, useFocusRequest } from "./focusRequest";

const PAUSE_LABEL = "Pause all sending";

function ErrorText({ message }: { message: string }) {
  return (
    <span role="alert" className="pause-error">
      {message}
    </span>
  );
}

/** Stands in while the state loads, so the header does not jump when the real button arrives. */
function PausePlaceholder() {
  return (
    <button className="btn btn-danger" type="button" disabled aria-label={`${PAUSE_LABEL} (loading)`}>
      {PAUSE_LABEL}
    </button>
  );
}

/** Pausing must be instant: one click, no questions. */
function PauseButton({ request }: { request: FocusRequest }) {
  const pause = usePause();
  const onPause = () => {
    request.ask("primary");
    pause.mutate(undefined, { onError: request.cancel });
  };
  return (
    <>
      <FocusButton
        className="btn btn-danger"
        target="primary"
        request={request}
        disabled={pause.isPending}
        refocusWhen={pause.isError}
        onClick={onPause}
      >
        {PAUSE_LABEL}
      </FocusButton>
      {pause.error && <ErrorText message={pause.error.message} />}
    </>
  );
}

/** Resuming must be deliberate: ask first. Mounted only while paused, so a later pause always
 *  starts from "Resume…" and a failed attempt's message cannot outlive the paused state. */
function ResumeFlow({ request }: { request: FocusRequest }) {
  const resume = useResume();
  const [confirming, setConfirming] = useState(false);

  const onAsk = () => {
    request.ask("confirm");
    setConfirming(true);
  };
  const onCancel = () => {
    request.ask("primary");
    resume.reset();
    setConfirming(false);
  };
  const onConfirm = () => {
    request.ask("primary");
    resume.mutate(undefined, { onError: request.cancel });
  };

  if (!confirming) {
    return (
      <FocusButton className="btn btn-quiet" target="primary" request={request} onClick={onAsk}>
        Resume…
      </FocusButton>
    );
  }
  return (
    <>
      <span>Resume all sending?</span>
      <FocusButton
        className="btn btn-primary"
        target="confirm"
        request={request}
        disabled={resume.isPending}
        refocusWhen={resume.isError}
        onClick={onConfirm}
      >
        Yes, resume
      </FocusButton>
      <button className="btn btn-quiet" type="button" onClick={onCancel}>
        Cancel
      </button>
      {resume.error && <ErrorText message={resume.error.message} />}
    </>
  );
}

function LoadFailure({ stale, busy, onRetry }: { stale: boolean; busy: boolean; onRetry: () => void }) {
  const message = stale ? "Couldn't refresh the pause state." : "Couldn't load the pause state.";
  return (
    <>
      <ErrorText message={message} />
      <button className="btn btn-quiet" type="button" disabled={busy} onClick={onRetry}>
        Retry
      </button>
    </>
  );
}

type ControlButtonsProps = { pending: boolean; paused: boolean; request: FocusRequest };

function ControlButtons({ pending, paused, request }: ControlButtonsProps) {
  if (pending) return <PausePlaceholder />;
  // A failed load lands here with paused = false on purpose: the kill switch must never disappear,
  // and pausing is idempotent.
  return paused ? <ResumeFlow request={request} /> : <PauseButton request={request} />;
}

export function PauseControl() {
  const control = useControl();
  const request = useFocusRequest();
  const paused = control.data?.global_pause === true;

  const onRetry = () => {
    // With data on screen the primary button stays mounted, so nothing would ever claim the request.
    if (control.data === undefined) request.ask("primary");
    void control.refetch();
  };

  return (
    <div className="pause-state">
      <span role="status" className="pause-live">
        {paused && <span className="badge badge-warn">Sending paused</span>}
      </span>
      <ControlButtons pending={control.isPending} paused={paused} request={request} />
      {control.isError && (
        <LoadFailure stale={control.data !== undefined} busy={control.isFetching} onRetry={onRetry} />
      )}
    </div>
  );
}
