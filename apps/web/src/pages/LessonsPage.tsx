import { type FormEvent, useState } from "react";
import { type Campaign, useCampaigns } from "../api/campaigns";
import {
  type Lesson,
  type LessonKind,
  useAddLesson,
  useDeleteLesson,
  useLessons,
  useSetLessonActive,
} from "../api/lessons";
import { formatDateTime } from "../lib/format";
import { ConfirmGroup } from "./ConfirmGroup";
import { ErrorAlert, SelectField, TextAreaField } from "./fields";

const NOTE_MAX_LENGTH = 300;

const TYPE_LABELS: Record<string, string> = { cold: "Cold email", reply: "Reply" };
const ORIGIN_LABELS: Record<string, string> = { redo: "Redo", reject: "Reject", manual: "Manual" };

/** The playbooks the campaigns carry, once each and sorted: a note for any other reaches no prompt (D27). */
function playbooksOf(campaigns: Campaign[]): string[] {
  return [...new Set(campaigns.map((campaign) => campaign.playbook))].sort();
}

function AddNote() {
  const add = useAddLesson();
  const campaigns = useCampaigns();
  const playbooks = playbooksOf(campaigns.data ?? []);
  const [chosen, setChosen] = useState("");
  const [kind, setKind] = useState<LessonKind>("cold");
  const [body, setBody] = useState("");
  const playbook = playbooks.includes(chosen) ? chosen : (playbooks[0] ?? "");
  const noCampaigns = campaigns.isSuccess && playbooks.length === 0;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    add.mutate({ playbook, kind, body: body.trim() }, { onSuccess: () => setBody("") });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <h2 className="panel-title">Add a note</h2>
      <SelectField label="Playbook" value={playbook} disabled={playbooks.length === 0} onChange={(e) => setChosen(e.target.value)}>
        {playbooks.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </SelectField>
      {noCampaigns && <p className="page-status">Create a campaign first.</p>}
      <ErrorAlert error={campaigns.error} />
      <SelectField label="Type" value={kind} onChange={(e) => setKind(e.target.value as LessonKind)}>
        <option value="cold">{TYPE_LABELS.cold}</option>
        <option value="reply">{TYPE_LABELS.reply}</option>
      </SelectField>
      <TextAreaField
        label="Note"
        rows={3}
        maxLength={NOTE_MAX_LENGTH}
        value={body}
        onChange={(e) => setBody(e.target.value)}
      />
      <ErrorAlert error={add.error} />
      {add.isSuccess && <p role="status" aria-label="Add result" className="panel-note">
          Note added.
        </p>}
      <div className="row">
        <button
          className="btn btn-primary"
          type="submit"
          disabled={add.isPending || playbook === "" || body.trim() === ""}
        >
          Add note
        </button>
      </div>
    </form>
  );
}

function NoteRow({ lesson }: { lesson: Lesson }) {
  const setActive = useSetLessonActive();
  const remove = useDeleteLesson();
  const [confirming, setConfirming] = useState(false);

  return (
    <tr>
      <td>{TYPE_LABELS[lesson.kind] ?? lesson.kind}</td>
      <td>{ORIGIN_LABELS[lesson.source] ?? lesson.source}</td>
      <td>{lesson.body}</td>
      <td className="mono">{formatDateTime(lesson.created_at)}</td>
      <td>{lesson.active ? "Yes" : "No"}</td>
      <td>
        {confirming ? (
          <ConfirmGroup
            label="Delete this note"
            text="Delete this note? The drafters stop seeing it."
            confirmLabel="Delete note"
            busy={remove.isPending}
            onConfirm={() => remove.mutate(lesson.id, { onSuccess: () => setConfirming(false) })}
            onCancel={() => setConfirming(false)}
          />
        ) : (
          <div className="row">
            <button
              className="btn"
              type="button"
              disabled={setActive.isPending}
              onClick={() => setActive.mutate({ id: lesson.id, active: !lesson.active })}
            >
              {lesson.active ? "Deactivate" : "Activate"}
            </button>
            <button className="btn btn-quiet" type="button" onClick={() => setConfirming(true)}>
              Delete
            </button>
          </div>
        )}
        <ErrorAlert error={setActive.error ?? remove.error} />
      </td>
    </tr>
  );
}

function groupByPlaybook(lessons: Lesson[]): [string, Lesson[]][] {
  const groups = new Map<string, Lesson[]>();
  for (const lesson of lessons) groups.set(lesson.playbook, [...(groups.get(lesson.playbook) ?? []), lesson]);
  return [...groups.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
}

export function LessonsPage() {
  const list = useLessons();
  const groups = groupByPlaybook(list.data ?? []);

  return (
    <section aria-labelledby="lessons-title" className="stack">
      <h1 id="lessons-title" className="page-title">
        Lessons
      </h1>
      <p className="panel-note">The 10 newest active notes of each playbook and type go into the drafter's prompt.</p>
      <AddNote />
      <ErrorAlert error={list.error} />
      {list.data && groups.length === 0 && (
        <p className="page-status">No notes yet. Redo and reject notes from the owner appear here, and you can add one by hand.</p>
      )}
      {groups.map(([playbook, notes], index) => (
        <section key={playbook} className="panel" aria-labelledby={`lessons-playbook-${index}`}>
          <h2 id={`lessons-playbook-${index}`} className="panel-title">
            {playbook}
          </h2>
          <table className="table" aria-label={`Notes of ${playbook}`}>
            <thead>
              <tr>
                <th scope="col">Type</th>
                <th scope="col">Origin</th>
                <th scope="col">Note</th>
                <th scope="col">Added</th>
                <th scope="col">Active</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {notes.map((lesson) => (
                <NoteRow key={lesson.id} lesson={lesson} />
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </section>
  );
}
