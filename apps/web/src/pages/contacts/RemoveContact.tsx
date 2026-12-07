import { useState } from "react";
import { useRemoveContact } from "../../api/contacts";
import { ConfirmGroup } from "../ConfirmGroup";
import { ErrorAlert } from "../fields";

export const REMOVE_TEXT =
  "Remove this contact? Nothing more is written to them, and any email to them that has not left is discarded. " +
  "It is kept under Show removed, never deleted.";

/** Remove a contact from the list; the first click only asks. */
export function RemoveContact({ contactId, name }: { contactId: number; name: string }) {
  const remove = useRemoveContact();
  const [asking, setAsking] = useState(false);
  return (
    <div className="stack-form">
      {asking ? (
        <ConfirmGroup
          label={`Confirm remove of ${name}`}
          text={REMOVE_TEXT}
          confirmLabel="Yes, remove"
          busy={remove.isPending}
          onConfirm={() => remove.mutate(contactId, { onSettled: () => setAsking(false) })}
          onCancel={() => setAsking(false)}
        />
      ) : (
        <button
          className="btn btn-quiet"
          type="button"
          aria-label={`Remove ${name}`}
          onClick={() => {
            remove.reset();
            setAsking(true);
          }}
        >
          Remove
        </button>
      )}
      <ErrorAlert error={remove.error} />
    </div>
  );
}
