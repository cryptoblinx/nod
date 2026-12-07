import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { type GateItem, useGate, useUpdateGate } from "../api/gate";
import { formatDateTime } from "../lib/format";
import { GATE_GUIDE } from "./gateGuide";

/** The API rejects a longer note. */
const NOTE_MAX_LENGTH = 2000;

type NoteFormProps = {
  note: string;
  onNoteChange: (note: string) => void;
  pending: boolean;
  error: string | null;
  onSave: (event: FormEvent<HTMLFormElement>) => void;
  onCancel: () => void;
};

/** Mounted only by a click on "Mark done…", so taking focus on mount is answering that click. */
function NoteForm({ note, onNoteChange, pending, error, onSave, onCancel }: NoteFormProps) {
  const noteId = useId();
  const noteRef = useRef<HTMLTextAreaElement>(null);
  const saveRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    noteRef.current?.focus();
  }, []);

  // Save is disabled while it runs, which drops focus; hand it back when a failure re-enables it.
  useEffect(() => {
    if (error) saveRef.current?.focus();
  }, [error]);

  return (
    <form className="note-form" onSubmit={onSave}>
      <label htmlFor={noteId}>How was this confirmed?</label>
      <textarea
        ref={noteRef}
        id={noteId}
        rows={3}
        maxLength={NOTE_MAX_LENGTH}
        value={note}
        onChange={(event) => onNoteChange(event.target.value)}
      />
      {error && (
        <p role="alert" className="alert alert-danger">
          {error}
        </p>
      )}
      <div className="row">
        <button ref={saveRef} className="btn btn-primary" type="submit" disabled={pending}>
          Save
        </button>
        <button className="btn btn-quiet" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function GateRow({ item }: { item: GateItem }) {
  const update = useUpdateGate();
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState("");
  const actionRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const error = update.error?.message ?? null;

  // Focus returns to the row's own button once a click has closed the form or finished an undo, and
  // only then, so a background refresh can never move it.
  useEffect(() => {
    if (editing || update.isPending || !returnFocus.current) return;
    returnFocus.current = false;
    actionRef.current?.focus();
  }, [editing, update.isPending]);

  // A failed undo leaves its button disabled-then-enabled and unfocused; give focus back.
  useEffect(() => {
    if (error && !editing) actionRef.current?.focus();
  }, [error, editing]);

  function openForm() {
    update.reset();
    setEditing(true);
  }

  function closeForm() {
    returnFocus.current = true;
    setEditing(false);
  }

  function cancel() {
    update.reset();
    closeForm();
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    update.mutate(
      { code: item.code, done: true, note },
      {
        onSuccess: () => {
          setNote("");
          closeForm();
        },
      },
    );
  }

  function undo() {
    update.mutate(
      { code: item.code, done: false, note: null },
      {
        onSuccess: () => {
          returnFocus.current = true;
        },
      },
    );
  }

  return (
    <li className="gate-item" data-done={item.done || undefined}>
      <span className="gate-code mono">{item.code}</span>
      <div className="gate-body">
        <p>{item.label}</p>
        <p className="gate-owner">Owner: {item.owner}</p>
        {GATE_GUIDE[item.code] && (
          <dl className="facts gate-guide">
            <dt>Must be true</dt>
            <dd>{GATE_GUIDE[item.code].mustBeTrue}</dd>
            <dt>How to check</dt>
            <dd>{GATE_GUIDE[item.code].howToCheck}</dd>
            <dt>The note says</dt>
            <dd>{GATE_GUIDE[item.code].noteSays}</dd>
          </dl>
        )}
        {item.done && item.done_at && (
          <p className="gate-done">
            Done {formatDateTime(item.done_at)} — {item.note}
          </p>
        )}
        {editing && (
          <NoteForm
            note={note}
            onNoteChange={setNote}
            pending={update.isPending}
            error={error}
            onSave={save}
            onCancel={cancel}
          />
        )}
        {!editing && error && (
          <p role="alert" className="alert alert-danger">
            {error}
          </p>
        )}
      </div>
      <div className="gate-actions">
        {item.done ? (
          <button ref={actionRef} className="btn btn-quiet" type="button" disabled={update.isPending} onClick={undo}>
            Undo
          </button>
        ) : (
          !editing && (
            <button ref={actionRef} className="btn" type="button" onClick={openForm}>
              Mark done…
            </button>
          )
        )}
      </div>
    </li>
  );
}

export function GatePanel() {
  const gate = useGate();
  if (gate.isPending) return <p className="page-status">Loading…</p>;
  if (gate.isError) {
    return (
      <p role="alert" className="alert alert-danger">
        {gate.error.message}
      </p>
    );
  }
  const total = gate.data.items.length;
  const done = gate.data.items.filter((item) => item.done).length;
  return (
    <section className="panel" aria-labelledby="gate-title">
      <h2 id="gate-title" className="panel-title">
        Live-sending gate
      </h2>
      <p className="panel-note">
        {gate.data.complete
          ? "All items are done: a live mailbox now sends to anyone, not only to the test addresses."
          : `Live sending stays locked until all ${total} items are done: ${done} of ${total} done.`}
      </p>
      <p className="panel-note">Tick an item only once it is true. Each one says what must be true and how to check it.</p>
      <ol className="gate-list">
        {gate.data.items.map((item) => (
          <GateRow key={item.code} item={item} />
        ))}
      </ol>
    </section>
  );
}
