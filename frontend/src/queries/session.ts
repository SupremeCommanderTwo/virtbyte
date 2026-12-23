import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  csrfHeaders,
  getAuthRequiredNotice,
  setAuthRequiredNotice,
  setCsrfToken,
  subscribeAuthRequiredNotice,
} from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { SessionView, SupportedLocale, UserAdminUpdateRequest, UserCreateRequest, UserProfileUpdate } from "../api/types";

const SESSION_RETRIES = 2;
const SESSION_RETRY_DELAY_MS = 1000;
const SESSION_REFRESH_MS = 10 * 60_000;
const UNAVAILABLE = "The Virtbyte backend is unreachable. Verify that the API server is running and try again.";

export const sessionKeys = {
  current: ["session"] as const,
  profile: ["profile"] as const,
  users: ["identity", "users"] as const,
};

export function useAuthRequiredNotice(): boolean {
  return React.useSyncExternalStore(
    subscribeAuthRequiredNotice,
    getAuthRequiredNotice,
    () => false
  );
}

export function useSession() {
  return useQuery({
    queryKey: sessionKeys.current,
    retry: SESSION_RETRIES,
    retryDelay: SESSION_RETRY_DELAY_MS,
    refetchInterval: SESSION_REFRESH_MS,
    queryFn: async () => {
      const session = unwrap(await api.GET("/auth/session"), "Could not read the session", {
        404: UNAVAILABLE,
        500: UNAVAILABLE,
        502: UNAVAILABLE,
        503: UNAVAILABLE,
        504: UNAVAILABLE,
      });
      setCsrfToken(session.csrf_token ?? null);
      if (session.authenticated) {
        setAuthRequiredNotice(false);
      }
      return session;
    },
  });
}

export function useLocalSignIn() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (v: { username: string; password: string }) => {
      const session = unwrap(
        await api.POST("/auth/local/login", { body: v }),
        "Invalid username or password"
      );
      setCsrfToken(session.csrf_token ?? null);
      return session;
    },
    onSuccess: (session) => {
      setAuthRequiredNotice(false);
      queryClient.setQueryData(sessionKeys.current, session);
      queryClient.invalidateQueries();
    },
  });
}

export function useSignOut() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () => ensureOk(await api.POST("/auth/logout"), "Could not sign out"),
    onSettled: () => {
      setCsrfToken(null);
      setAuthRequiredNotice(false);
      queryClient.invalidateQueries();
    },
  });
}

export function useProfile({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: sessionKeys.profile,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/profile"), "Could not load user profile"),
  });
}

export function useUpdateProfile() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: UserProfileUpdate) =>
      unwrap(await api.PATCH("/api/v1/profile", { body }), "Could not update profile"),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: sessionKeys.profile });
      queryClient.invalidateQueries({ queryKey: sessionKeys.current });
      queryClient.invalidateQueries({ queryKey: sessionKeys.users });
    },
  });
}

export function useUpdateLocale() {
  const queryClient = useQueryClient();
  const isCurrentSession = (userId: string | null) => {
    const session = queryClient.getQueryData<SessionView>(sessionKeys.current);
    return Boolean(
      session?.authenticated &&
      (session.user_id ?? null) === userId &&
      (session.csrf_token ?? null) === (csrfHeaders()["x-csrf-token"] ?? null)
    );
  };

  return useMutation({
    scope: { id: "profile-locale" },
    mutationFn: async ({ locale, userId }: { locale: SupportedLocale | null; userId: string | null }) => {
      if (!isCurrentSession(userId)) return null;
      return unwrap(await api.PATCH("/api/v1/profile/locale", { body: { locale } }), "Could not save language preference");
    },
    onSuccess: (updated, { userId }) => {
      if (!updated || !isCurrentSession(userId)) return;
      queryClient.setQueryData(sessionKeys.current, (prev: Record<string, unknown> | undefined) =>
        prev ? { ...prev, locale: updated.locale ?? null } : prev
      );
      queryClient.setQueryData(sessionKeys.profile, (prev: Record<string, unknown> | undefined) =>
        prev ? { ...prev, locale: updated.locale ?? null } : prev
      );
    },
  });
}

export function useUsers({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: sessionKeys.users,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/identity/users"), "Could not load users"),
  });
}

export function useCreateUser() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: UserCreateRequest) =>
      unwrap(await api.POST("/api/v1/identity/users", { body }), "Could not create user"),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: sessionKeys.users }),
  });
}

export function useAdminUpdateUser() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (v: { userId: string; body: UserAdminUpdateRequest }) =>
      unwrap(
        await api.PATCH("/api/v1/identity/users/{user_id}", {
          params: { path: { user_id: v.userId } },
          body: v.body,
        }),
        "Could not update user"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: sessionKeys.users });
      queryClient.invalidateQueries({ queryKey: sessionKeys.profile });
      queryClient.invalidateQueries({ queryKey: sessionKeys.current });
    },
  });
}

export function useDeleteUser() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (userId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/identity/users/{user_id}", {
          params: { path: { user_id: userId } },
        }),
        "Could not delete user"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: sessionKeys.users }),
  });
}
