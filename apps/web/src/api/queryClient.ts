import { QueryCache, QueryClient } from "@tanstack/react-query";
import { ME_KEY } from "./auth";
import { ApiError } from "./client";

/** A 401 on any data query means the session ended: mark the user signed out.
 *  Mutations (sign-in included) keep their own 401s so their messages stay visible. */
export function createQueryClient(): QueryClient {
  const queryClient: QueryClient = new QueryClient({
    queryCache: new QueryCache({
      onError: (error, query) => {
        if (error instanceof ApiError && error.status === 401 && query.queryKey[0] !== ME_KEY[0]) {
          queryClient.setQueryData(ME_KEY, null);
        }
      },
    }),
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false },
      mutations: { retry: false },
    },
  });
  return queryClient;
}
