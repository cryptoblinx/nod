import { useEffect, useRef } from "react";

type Props = {
  /** The accessible name of the group, so a screen reader announces what is being confirmed. */
  label: string;
  /** What will happen, in a sentence the person can check before agreeing. */
  text: string;
  confirmLabel: string;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
};

/** An inline "are you sure": mounted only after the first click, so taking focus on mount answers that click. */
export function ConfirmGroup({ label, text, confirmLabel, busy, onConfirm, onCancel }: Props) {
  const confirmRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    confirmRef.current?.focus();
  }, []);
  return (
    <div className="row" role="group" aria-label={label}>
      <p>{text}</p>
      <button ref={confirmRef} className="btn btn-primary" type="button" disabled={busy} onClick={onConfirm}>
        {confirmLabel}
      </button>
      <button className="btn btn-quiet" type="button" onClick={onCancel}>
        Cancel
      </button>
    </div>
  );
}
