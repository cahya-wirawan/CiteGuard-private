import { expect, test, vi } from "vitest";

import { api, ApiError, describeError, NetworkError } from "@/lib/api";
import { installFakeApi, json, problem } from "@/test/fakeApi";

test("parses problem documents into ApiError", async () => {
  const fake = installFakeApi({ session: "valid" });
  fake.on("POST /api/v1/projects", () =>
    problem(422, "validation_failed", "The request is invalid.", {
      errors: [{ loc: ["body", "title"], msg: "String should have at most 200 characters", type: "string_too_long" }],
    }),
  );

  const error = await api.createProject("x".repeat(300)).catch((e: unknown) => e);

  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({ status: 422, code: "validation_failed" });
  expect(describeError(error)).toBe("String should have at most 200 characters");
});

test("a response that is not a problem document still becomes an ApiError", async () => {
  installFakeApi();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Bad Gateway</html>", { status: 502 })));

  await expect(api.listProjects()).rejects.toMatchObject({ status: 502, code: "http_502" });
});

test("a failed connection becomes a NetworkError", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));

  const error = await api.authConfig().catch((e: unknown) => e);

  expect(error).toBeInstanceOf(NetworkError);
  expect(describeError(error)).toBe("The CiteGuard API could not be reached.");
});

test("an expired access token is refreshed once and the request retried", async () => {
  const fake = installFakeApi({ session: "expired", projects: [] });

  await expect(api.listProjects()).resolves.toEqual([]);

  expect(fake.calls).toEqual([
    "GET /api/v1/projects",
    "POST /api/v1/auth/refresh",
    "GET /api/v1/projects",
  ]);
});

test("requests that expire together share one refresh", async () => {
  const fake = installFakeApi({ session: "expired" });

  await Promise.all([api.listProjects(), api.me(), api.listProjects()]);

  expect(fake.calls.filter((call) => call === "POST /api/v1/auth/refresh")).toHaveLength(1);
});

test("a rejected refresh ends the session", async () => {
  const fake = installFakeApi({ session: "expired" });
  fake.refreshWorks = false;

  await expect(api.listProjects()).rejects.toMatchObject({ status: 401, code: "not_authenticated" });
  await expect(api.me()).resolves.toBeNull();
});

test("not_authenticated does not trigger a refresh", async () => {
  const fake = installFakeApi({ session: "none" });

  await expect(api.me()).resolves.toBeNull();

  expect(fake.calls).toEqual(["GET /api/v1/auth/me"]);
});

test("requests are same-origin JSON under /api/v1", async () => {
  installFakeApi({ session: "valid" });
  const fetchMock = vi.mocked(fetch);

  await api.createProject("Thesis");

  const [url, init] = fetchMock.mock.calls[0]!;
  expect(url).toBe("/api/v1/projects");
  expect(init?.credentials).toBe("same-origin");
  expect(new Headers(init?.headers).get("content-type")).toBe("application/json");
  expect(init?.body).toBe(JSON.stringify({ title: "Thesis" }));
});

test("login posts to the URL from /auth/config", async () => {
  installFakeApi();
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => json(200, { id: "1" }));
  vi.stubGlobal("fetch", fetchMock);

  await api.login("/api/v1/auth/dev/login", "a@b.c", "secret-password");

  expect(fetchMock.mock.calls[0]![0]).toBe("/api/v1/auth/dev/login");
});
