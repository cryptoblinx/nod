import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { type ContactRow, LEVELS, type Level, type ManualContact, useAddContact, useEditContact } from "../../api/contacts";
import { ErrorAlert, SelectField, TextField } from "../fields";

const LEVEL_LABELS: Record<Level, string> = { business_owner: "Owner", coo: "COO", director: "Director", manager: "Manager" };

type Values = { name: string; job_title: string; job_level: string; email: string; source_detail: string; linkedin_url: string };

/** Optional fields that were left empty are not sent. */
function toContact(values: Values): ManualContact {
  const contact: ManualContact = {
    name: values.name.trim(),
    email: values.email.trim(),
    source_detail: values.source_detail.trim(),
  };
  if (values.job_title.trim()) contact.job_title = values.job_title.trim();
  if (values.job_level) contact.job_level = values.job_level as Level;
  if (values.linkedin_url.trim()) contact.linkedin_url = values.linkedin_url.trim();
  return contact;
}

const EMPTY: Values = { name: "", job_title: "", job_level: "", email: "", source_detail: "", linkedin_url: "" };

/** An existing contact's details as the starting values of its edit form. */
function valuesOf(contact: ContactRow): Values {
  return {
    name: contact.name ?? "",
    job_title: contact.job_title ?? "",
    job_level: contact.job_level && (LEVELS as readonly string[]).includes(contact.job_level) ? contact.job_level : "",
    email: contact.email ?? "",
    source_detail: contact.source_detail ?? "",
    linkedin_url: contact.linkedin_url ?? "",
  };
}

/** Add a decision-maker to a lead, or (with `editing`) correct an existing contact. */
type Props = { leadId: string; editing?: ContactRow; onDone: () => void };

/** Mounted by a click on "Add…" or "Edit", so taking focus on mount answers that click. */
export function ContactForm({ leadId, editing, onDone }: Props) {
  const add = useAddContact();
  const edit = useEditContact();
  const [values, setValues] = useState<Values>(() => (editing ? valuesOf(editing) : EMPTY));
  const nameId = useId();
  const nameRef = useRef<HTMLInputElement>(null);
  const saving = editing ? edit : add;

  useEffect(() => {
    nameRef.current?.focus();
  }, []);

  const set = (field: keyof Values) => (value: string) => setValues((current) => ({ ...current, [field]: value }));

  const canSubmit = Boolean(values.name.trim() && values.email.trim() && values.source_detail.trim());

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (editing) {
      edit.mutate({ contactId: editing.contact_id, contact: toContact(values) }, { onSuccess: onDone });
    } else {
      add.mutate({ leadId, contact: toContact(values) }, { onSuccess: onDone });
    }
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate aria-label={editing ? "Edit contact" : "Add contact"}>
      <div className="form-grid">
        <div className="field">
          <label htmlFor={nameId}>Name</label>
          <input
            id={nameId}
            ref={nameRef}
            required
            maxLength={200}
            value={values.name}
            onChange={(event) => set("name")(event.target.value)}
          />
        </div>
        <TextField label="Role" maxLength={200} value={values.job_title} onChange={(e) => set("job_title")(e.target.value)} />
        <SelectField label="Level" value={values.job_level} onChange={(e) => set("job_level")(e.target.value)}>
          <option value="">Not specified</option>
          {LEVELS.map((level) => (
            <option key={level} value={level}>
              {LEVEL_LABELS[level]}
            </option>
          ))}
        </SelectField>
        <TextField
          label="Email"
          type="email"
          required
          maxLength={320}
          value={values.email}
          onChange={(e) => set("email")(e.target.value)}
        />
        <TextField
          label="Where it comes from"
          required
          maxLength={500}
          value={values.source_detail}
          onChange={(e) => set("source_detail")(e.target.value)}
        />
        <TextField
          label="LinkedIn URL (optional)"
          maxLength={500}
          value={values.linkedin_url}
          onChange={(e) => set("linkedin_url")(e.target.value)}
        />
      </div>
      {editing && (
        <p className="panel-note">
          A new name or email sends this contact's drafts not yet approved back to be written again for the new person.
        </p>
      )}
      <ErrorAlert error={saving.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={saving.isPending || !canSubmit}>
          {editing ? "Save contact" : "Add contact"}
        </button>
        <button className="btn btn-quiet" type="button" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}
