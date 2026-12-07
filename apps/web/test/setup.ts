import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { setCsrfToken } from "../src/api/client";

// findBy and waitFor give up after 1 s by default, which a busy machine can exceed.
configure({ asyncUtilTimeout: 10_000 });

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
