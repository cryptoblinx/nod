import { useState } from "react";
import { useAcceptDoubtful } from "../../api/contacts";
import { ConfirmGroup } from "../ConfirmGroup";
import { ErrorAlert } from "../fields";

export const ACCEPT_TEXT = "The address is catch-all: the server accepts anything. Accept anyway?";

/** The owner's call on a catch-all address: the first click only asks, the second one accepts. */
export function AcceptDoubtful({ contactId }: { contactId: number }) {
  const accept = useAcceptDoubtful();
  const [asking, setAsking] = useState(false);
  return (
    <div className="stack-form">
      {asking ? (
        <ConfirmGroup
          label="Confirm accept"
          text={ACCEPT_TEXT}
          confirmLabel="Yes, accept"
          busy={accept.isPending}
          onConfirm={() => accept.mutate(contactId)}
          onCancel={() => setAsking(false)}
        />
      ) : (
        <div className="row">
          <button
            className="btn"
            type="button"
            onClick={() => {
              accept.reset();
              setAsking(true);
            }}
          >
            Accept
          </button>
        </div>
      )}
      <ErrorAlert error={accept.error} />
    </div>
  );
}
