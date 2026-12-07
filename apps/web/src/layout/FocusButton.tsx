import { type ComponentProps, useEffect, useRef } from "react";
import type { FocusRequest, FocusTarget } from "./focusRequest";

type FocusButtonProps = Omit<ComponentProps<"button">, "ref" | "type"> & {
  target: FocusTarget;
  request: FocusRequest;
  /** Focus the button again when this turns true, e.g. after a failure re-enabled it. */
  refocusWhen?: boolean;
};

/** A button that takes focus when it appears in answer to a click, and never otherwise. */
export function FocusButton({ target, request, refocusWhen = false, ...props }: FocusButtonProps) {
  const ref = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (request.claim(target)) ref.current?.focus();
  }, [request, target]);

  useEffect(() => {
    if (refocusWhen) ref.current?.focus();
  }, [refocusWhen]);

  return <button ref={ref} type="button" {...props} />;
}
