import { MutationObserver, type QueryClient } from "@tanstack/react-query";
import { beforeEach, expect, test } from "vitest";
import { ME_KEY } from "../src/api/auth";
import { ApiError } from "../src/api/client";
import { createQueryClient } from "../src/api/queryClient";
import { ME } from "./fetchMock";

let client: QueryClient;

beforeEach(() => {
  client = createQueryClient();
  client.setQueryData(ME_KEY, ME);
});

const reject = (status: number) => () => Promise.reject(new ApiError(status, "failed"));

test("a 401 on a data query marks the user signed out", async () => {
  await client.fetchQuery({ queryKey: ["leads"], queryFn: reject(401) }).catch(() => {});
  expect(client.getQueryData(ME_KEY)).toBeNull();
});

test("a non-401 failure on a data query leaves the session alone", async () => {
  await client.fetchQuery({ queryKey: ["leads"], queryFn: reject(500) }).catch(() => {});
  expect(client.getQueryData(ME_KEY)).toEqual(ME);
});

test("a 401 on the me query itself is not forced to null by the handler", async () => {
  await client.fetchQuery({ queryKey: ME_KEY, queryFn: reject(401) }).catch(() => {});
  expect(client.getQueryData(ME_KEY)).toEqual(ME);
});

test("a 401 on a mutation never signs the user out", async () => {
  await new MutationObserver(client, { mutationFn: reject(401) }).mutate().catch(() => {});
  expect(client.getQueryData(ME_KEY)).toEqual(ME);
});
