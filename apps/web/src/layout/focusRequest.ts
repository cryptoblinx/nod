import { useMemo, useRef } from "react";

/** Which control should take keyboard focus next. */
export type FocusTarget = "primary" | "confirm";

/** One pending request at most. Only click handlers `ask`; a control `claim`s it when it appears,
 *  so a background refresh, which never asks, can never move focus. */
export type FocusRequest = {
  ask: (target: FocusTarget) => void;
  cancel: () => void;
  claim: (target: FocusTarget) => boolean;
};

export function useFocusRequest(): FocusRequest {
  const pending = useRef<FocusTarget | null>(null);
  return useMemo(
    () => ({
      ask: (target) => {
        pending.current = target;
      },
      cancel: () => {
        pending.current = null;
      },
      claim: (target) => {
        if (pending.current !== target) return false;
        pending.current = null;
        return true;
      },
    }),
    [],
  );
}
