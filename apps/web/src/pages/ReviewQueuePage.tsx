import { useCallback, useRef, useState } from "react";
import { IN_REVIEW, type ReviewItem, type ReviewQueue, useReviewQueue } from "../api/review";
import { ApprovedNotice } from "./review/ApprovedNotice";
import { DaySummary } from "./review/DaySummary";
import { RepliesPanel } from "./review/RepliesPanel";
import { type CardActions, type Draft, MessageCard, type Panel } from "./review/MessageCard";
import { useReviewActions } from "./review/useReviewActions";
import { useReviewKeys } from "./review/useReviewKeys";

const AUTONOMOUS = "autonomous";
const UNSAVED = "Save your edit before approving.";

type StoredDraft = Draft & { hash: string };

function ReviewQueueView({ queue }: { queue: ReviewQueue }) {
  const actions = useReviewActions();
  const listRef = useRef<HTMLDivElement>(null);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [open, setOpen] = useState<{ id: number; panel: Exclude<Panel, null> } | null>(null);
  const [drafts, setDrafts] = useState<Readonly<Record<number, StoredDraft>>>({});
  const [discardNote, setDiscardNote] = useState("");
  const [approved, setApproved] = useState<ReviewItem | null>(null);
  const closeApproved = useCallback(() => setApproved(null), []);

  const waiting = queue.items.filter((item) => !item.sample || queue.mode !== AUTONOMOUS);
  const sample = queue.mode === AUTONOMOUS ? queue.items.filter((item) => item.sample) : [];
  const ordered = [...waiting, ...sample];
  const active = ordered.find((item) => item.id === activeId) ?? ordered[0];

  // A draft only counts while the server text it was typed over is still the one on screen.
  const draftOf = (item: ReviewItem): Draft => {
    const stored = drafts[item.id];
    return stored && stored.hash === item.content_hash ? stored : { subject: item.subject, body: item.body };
  };
  const isDirty = (item: ReviewItem) => {
    const draft = draftOf(item);
    return draft.subject !== item.subject || draft.body !== item.body;
  };

  function cardElement(id: number): HTMLElement | null {
    return listRef.current?.querySelector<HTMLElement>(`[data-card-id="${id}"]`) ?? null;
  }

  function moveTo(item: ReviewItem | undefined) {
    if (!item) return;
    setActiveId(item.id);
    const card = cardElement(item.id);
    card?.focus();
    card?.scrollIntoView?.({ block: "nearest" });
  }

  function step(offset: number) {
    if (!active) return;
    moveTo(ordered[ordered.indexOf(active) + offset]);
  }

  /** After an action settles, the next card (or the one before the last) takes over. */
  function advanceFrom(item: ReviewItem) {
    const index = ordered.indexOf(item);
    moveTo(ordered[index + 1] ?? ordered[index - 1]);
    setOpen(null);
  }

  /** Closing a panel hands focus back to its card, so it does not fall to the page. */
  function closePanel() {
    if (open) cardElement(open.id)?.focus();
    setOpen(null);
  }

  async function approve(item: ReviewItem) {
    if (item.status !== IN_REVIEW) return;
    if (isDirty(item)) return actions.fail(item.id, UNSAVED);
    const saved = await actions.approve(item);
    if (!saved) return;
    setApproved(saved);
    advanceFrom(item);
  }

  async function discard(item: ReviewItem) {
    if (await actions.discard(item, discardNote)) advanceFrom(item);
  }

  /** Every discard starts with an empty note: a note belongs to the email it was written for. */
  function openDiscard(item: ReviewItem) {
    setDiscardNote("");
    setOpen({ id: item.id, panel: "discard" });
  }

  const cardActions: CardActions = {
    focus: (item) => setActiveId(item.id),
    changeDraft: (item, draft) => setDrafts((current) => ({ ...current, [item.id]: { ...draft, hash: item.content_hash } })),
    approve: (item) => void approve(item),
    save: (item) => {
      const draft = draftOf(item);
      void actions.save(item, draft.subject, draft.body);
    },
    openRedo: (item) => setOpen({ id: item.id, panel: "redo" }),
    submitRedo: (item, note) => void actions.redo(item, note).then((ok) => ok && advanceFrom(item)),
    openDiscard,
    changeDiscardNote: setDiscardNote,
    confirmDiscard: (item) => void discard(item),
    closePanel,
  };

  useReviewKeys({
    approve: () => active && void approve(active),
    edit: () => {
      if (active) cardElement(active.id)?.querySelector("textarea")?.focus();
    },
    redo: () => active && setOpen({ id: active.id, panel: "redo" }),
    discard: () => active && openDiscard(active),
    next: () => step(1),
    previous: () => step(-1),
    confirm: () => {
      const target = open?.panel === "discard" ? ordered.find((item) => item.id === open.id) : undefined;
      if (target) void discard(target);
      return target !== undefined;
    },
    dismiss: closePanel,
  });

  const renderCard = (item: ReviewItem) => (
    <MessageCard
      key={item.id}
      item={item}
      draft={draftOf(item)}
      dirty={isDirty(item)}
      active={item.id === active?.id}
      busy={actions.busy.has(item.id)}
      error={actions.errors[item.id]}
      panel={open?.id === item.id ? open.panel : null}
      discardNote={discardNote}
      actions={cardActions}
    />
  );

  return (
    <>
      <div className="counters" aria-label="Today's counters">
        <p>
          <span className="counter-value">First emails {queue.first_today} of {queue.first_cap}</span>
        </p>
        <p>
          <span className="counter-value">Follow-ups {queue.follow_ups_today}</span>{" "}
          <span className="counter-cap">of {queue.follow_up_cap}</span>
        </p>
      </div>
      <p className="page-status">
        Keys: <kbd>A</kbd> approve, <kbd>E</kbd> edit, <kbd>R</kbd> redo, <kbd>D</kbd> discard, <kbd>J</kbd>/<kbd>K</kbd>{" "}
        next and previous, <kbd>Esc</kbd> leave a field.
      </p>
      {approved && <ApprovedNotice key={approved.id} item={approved} onClose={closeApproved} />}
      {queue.summary && <DaySummary summary={queue.summary} />}
      <div ref={listRef} className="stack">
        {waiting.length === 0 && <p className="page-status">Nothing waiting for review.</p>}
        {waiting.map(renderCard)}
        {sample.length > 0 && (
          <section aria-labelledby="sample-title" className="stack">
            <h2 id="sample-title" className="panel-title">
              Sample to check
            </h2>
            <p className="panel-note">Autonomous mode sent these without asking. Look at a few.</p>
            {sample.map(renderCard)}
          </section>
        )}
      </div>
    </>
  );
}

export function ReviewQueuePage() {
  const queue = useReviewQueue();
  return (
    <section aria-labelledby="review-title" className="stack">
      <h1 id="review-title" className="page-title">
        Review
      </h1>
      {queue.isPending && <p className="page-status">Loading…</p>}
      {queue.isError && (
        <p role="alert" className="alert alert-danger">
          {queue.error.message}
        </p>
      )}
      <RepliesPanel />
      {queue.data && <ReviewQueueView queue={queue.data} />}
    </section>
  );
}
