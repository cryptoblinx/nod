import { useEffect, useRef } from "react";

export type ReviewKeyHandlers = {
  approve: () => void;
  edit: () => void;
  redo: () => void;
  discard: () => void;
  next: () => void;
  previous: () => void;
  /** Enter while a discard waits for its confirmation. Returns true when it handled the key. */
  confirm: () => boolean;
  /** Esc outside a field: closes whatever is open. */
  dismiss: () => void;
};

const TEXT_TAGS = new Set(["INPUT", "TEXTAREA", "SELECT"]);

function isTextEntry(target: EventTarget | null): target is HTMLElement {
  if (!(target instanceof HTMLElement)) return false;
  return TEXT_TAGS.has(target.tagName) || target.isContentEditable || target.closest("[contenteditable]:not([contenteditable=false])") !== null;
}

const INTERACTIVE = "button, a[href], summary, [role=button], [role=link]";

function isInteractive(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && target.closest(INTERACTIVE) !== null;
}

function isConfirmControl(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && target.closest("[data-confirm]") !== null;
}

/** One document-level listener. No key acts while focus is in a field; Esc leaves the field first. */
export function useReviewKeys(handlers: ReviewKeyHandlers): void {
  const latest = useRef(handlers);
  useEffect(() => {
    latest.current = handlers;
  });

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
      // Holding a key repeats it; an approve must never fire on a card the user has not read.
      if (event.repeat) return;
      const h = latest.current;
      if (isTextEntry(event.target)) {
        if (event.key !== "Escape") return;
        const card = event.target.closest<HTMLElement>("[data-card-id]");
        event.target.blur();
        card?.focus();
        h.dismiss();
        return;
      }
      if (event.key === "Escape") return h.dismiss();
      if (event.key === "Enter") {
        // On a button or link Enter belongs to that control (Keep, Cancel); only the confirm button shares it.
        if (isInteractive(event.target) && !isConfirmControl(event.target)) return;
        if (h.confirm()) event.preventDefault();
        return;
      }
      const actions: Record<string, () => void> = {
        a: h.approve,
        e: h.edit,
        r: h.redo,
        d: h.discard,
        j: h.next,
        k: h.previous,
      };
      const act = actions[event.key.toLowerCase()];
      if (!act) return;
      // `e` and `r` would otherwise type their letter into the field they are about to focus.
      event.preventDefault();
      act();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);
}
