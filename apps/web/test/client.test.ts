import { describe, expect, test, vi } from "vitest";
import { ApiError, api, setCsrfToken } from "../src/api/client";
import { csrfHeaderOf, mockApi } from "./fetchMock";

describe("api client", () => {
  test("sends the CSRF token on state-changing requests only", async () => {
    const fetchMock = mockApi(
      {
        "GET /api/thing": () => ({ status: 200, body: { ok: true } }),
        "POST /api/thing": () => ({ status: 200, body: { ok: true } }),
      },
      { defaults: false },
    );
    setCsrfToken("csrf-abc");
    await api("/api/thing");
    await api("/api/thing", { method: "POST", body: { a: 1 } });
    const [getCall, postCall] = fetchMock.mock.calls;
    expect(csrfHeaderOf(getCall)).toBeNull();
    expect(csrfHeaderOf(postCall)).toBe("csrf-abc");
    expect(postCall[1]?.body).toBe(JSON.stringify({ a: 1 }));
  });

  test("turns an error response into an ApiError with the server's message", async () => {
    mockApi({ "GET /api/x": () => ({ status: 409, body: { detail: "Already done." } }) }, { defaults: false });
    await expect(api("/api/x")).rejects.toMatchObject({ status: 409, message: "Already done." });
  });

  test("uses a generic message when the detail is not text", async () => {
    mockApi({ "GET /api/x": () => ({ status: 422, body: { detail: [{ msg: "bad" }] } }) }, { defaults: false });
    await expect(api("/api/x")).rejects.toThrow("Request failed (422).");
  });

  test("returns undefined for 204", async () => {
    mockApi({ "POST /api/x": () => ({ status: 204 }) }, { defaults: false });
    await expect(api("/api/x", { method: "POST" })).resolves.toBeUndefined();
  });

  test("a 401 is reported to the caller, never acted on here", async () => {
    mockApi({ "GET /api/x": () => ({ status: 401, body: { detail: "Not signed in." } }) }, { defaults: false });
    // jsdom does not implement navigation, so a real Location can never show a redirect.
    // A recording stand-in can: any assign/replace call or href write is observable.
    const startHref = window.location.href;
    const location = { href: startHref, assign: vi.fn(), replace: vi.fn() };
    vi.stubGlobal("location", location);

    const error = await api("/api/x").catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(401);
    expect(location.assign).not.toHaveBeenCalled();
    expect(location.replace).not.toHaveBeenCalled();
    expect(location.href).toBe(startHref);
  });
});
