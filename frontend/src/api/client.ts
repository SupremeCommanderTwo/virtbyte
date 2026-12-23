import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "./schema";

const CSRF_HEADER = "x-csrf-token";
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

type AuthRequiredListener = () => void;

let csrfToken: string | null = null;
let authRequiredNotice = false;
const authRequiredListeners = new Set<AuthRequiredListener>();
const noticeListeners = new Set<AuthRequiredListener>();

/** Remember the proof the backend issued with the session. */
export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

/** Update whether the login screen should explain that a session expired. */
export function setAuthRequiredNotice(active: boolean): void {
  if (authRequiredNotice === active) return;
  authRequiredNotice = active;
  for (const listener of noticeListeners) {
    listener();
  }
}

/** Read the current session-expired notice flag for reactive hooks. */
export function getAuthRequiredNotice(): boolean {
  return authRequiredNotice;
}

/** Subscribe to changes in the session-expired notice flag. */
export function subscribeAuthRequiredNotice(listener: AuthRequiredListener): () => void {
  noticeListeners.add(listener);
  return () => {
    noticeListeners.delete(listener);
  };
}

/** Subscribe to HTTP 401 session-authentication failures. */
export function onAuthenticationRequired(listener: AuthRequiredListener): () => void {
  authRequiredListeners.add(listener);
  return () => {
    authRequiredListeners.delete(listener);
  };
}

/** Clear cached CSRF proof and notify listeners to return to login. */
export function notifyAuthenticationRequired(): void {
  setCsrfToken(null);
  for (const listener of authRequiredListeners) {
    listener();
  }
}

/** The CSRF proof for requests that bypass the generated client, such as uploads. */
export function csrfHeaders(): Record<string, string> {
  return csrfToken ? { [CSRF_HEADER]: csrfToken } : {};
}

function isSessionProtectedRequest(rawUrl: string): boolean {
  try {
    const { pathname } = new URL(rawUrl, "http://localhost");
    return pathname !== "/auth/local/login" && pathname !== "/auth/session";
  } catch {
    return true;
  }
}

const csrf: Middleware = {
  onRequest({ request }) {
    if (!SAFE_METHODS.has(request.method) && csrfToken) {
      request.headers.set(CSRF_HEADER, csrfToken);
    }
    return request;
  },
};

const authGuard: Middleware = {
  onResponse({ request, response }) {
    if (response.status === 401 && isSessionProtectedRequest(request.url)) {
      notifyAuthenticationRequired();
    }
    return response;
  },
};

export const api = createClient<paths>({ credentials: "same-origin" });
api.use(csrf);
api.use(authGuard);
