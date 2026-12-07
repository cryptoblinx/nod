import { useCallback, useRef, useState } from "react";
import { type ReviewItem, useApprove, useDiscard, useEditMessage, useRedo } from "../../api/review";

/**
 * The four mutations with a per-email error and busy flag. Several emails can be in flight at once
 * (A on one card, then A on the next), so errors live here, not in the shared mutation objects.
 * Every action resolves to true on success and never throws.
 */
export function useReviewActions() {
  const approve = useApprove();
  const edit = useEditMessage();
  const redo = useRedo();
  const discard = useDiscard();
  const [errors, setErrors] = useState<Readonly<Record<number, string>>>({});
  const [busy, setBusy] = useState<ReadonlySet<number>>(new Set());
  const inFlight = useRef(new Set<number>());

  const fail = useCallback((id: number, message: string) => {
    setErrors((current) => ({ ...current, [id]: message }));
  }, []);

  const run = useCallback(
    async (id: number, job: () => Promise<unknown>): Promise<boolean> => {
      if (inFlight.current.has(id)) return false; // a key repeat or double click
      inFlight.current.add(id);
      setBusy(new Set(inFlight.current));
      setErrors((current) => {
        const next = { ...current };
        delete next[id];
        return next;
      });
      try {
        await job();
        return true;
      } catch (error) {
        fail(id, error instanceof Error ? error.message : "Something went wrong.");
        return false;
      } finally {
        inFlight.current.delete(id);
        setBusy(new Set(inFlight.current));
      }
    },
    [fail],
  );

  return {
    errors,
    busy,
    fail,
    /** Resolves to the approved email (with its send time), or null when the approval failed. */
    approve: async (item: ReviewItem): Promise<ReviewItem | null> => {
      let saved: ReviewItem | null = null;
      const ok = await run(item.id, async () => {
        saved = await approve.mutateAsync({ id: item.id, hash: item.content_hash });
      });
      return ok ? saved : null;
    },
    save: (item: ReviewItem, subject: string, body: string) =>
      run(item.id, () => edit.mutateAsync({ id: item.id, subject, body })),
    redo: (item: ReviewItem, note: string) => run(item.id, () => redo.mutateAsync({ id: item.id, note })),
    discard: (item: ReviewItem, note?: string) => run(item.id, () => discard.mutateAsync({ id: item.id, note })),
  };
}
