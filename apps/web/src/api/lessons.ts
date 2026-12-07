import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type LessonKind = "cold" | "reply";
export type Lesson = {
  id: number;
  playbook: string;
  kind: LessonKind;
  source: "redo" | "reject" | "manual";
  body: string;
  message_id: number | null;
  active: boolean;
  created_at: string;
  created_by: string;
};
export type NewLesson = { playbook: string; kind: LessonKind; body: string };

export const LESSONS_KEY = ["lessons"] as const;

export function useLessons(playbook?: string) {
  const url = playbook === undefined ? "/api/lessons" : `/api/lessons?playbook=${encodeURIComponent(playbook)}`;
  return useQuery({ queryKey: [...LESSONS_KEY, playbook ?? null], queryFn: () => api<Lesson[]>(url) });
}

function useLessonMutation<TVars, TResult>(request: (vars: TVars) => Promise<TResult>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: LESSONS_KEY }),
  });
}

export function useAddLesson() {
  return useLessonMutation((lesson: NewLesson) => api<Lesson>("/api/lessons", { method: "POST", body: lesson }));
}

export function useSetLessonActive() {
  return useLessonMutation(({ id, active }: { id: number; active: boolean }) =>
    api<Lesson>(`/api/lessons/${id}`, { method: "PATCH", body: { active } }),
  );
}

export function useDeleteLesson() {
  return useLessonMutation((id: number) => api<void>(`/api/lessons/${id}`, { method: "DELETE" }));
}
