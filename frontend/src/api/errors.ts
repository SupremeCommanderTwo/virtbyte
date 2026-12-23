import { notifyAuthenticationRequired } from "./client";

interface Outcome<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

type Overrides = Partial<Record<number, string>>;

/** A request the backend refused. The message is safe to show to the user. */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function unwrap<T>(outcome: Outcome<T>, fallback: string, overrides: Overrides = {}): T {
  if (!outcome.response.ok || outcome.data === undefined) throw refusal(outcome, fallback, overrides);
  return outcome.data;
}

export function ensureOk(outcome: Outcome<unknown>, fallback: string, overrides: Overrides = {}): void {
  if (!outcome.response.ok) throw refusal(outcome, fallback, overrides);
}

function refusal(outcome: Outcome<unknown>, fallback: string, overrides: Overrides): ApiError {
  const status = outcome.response.status;
  const detail = detailOf(outcome.error);
  if (status === 401 && detail === "authentication required") {
    notifyAuthenticationRequired();
  }
  return new ApiError(overrides[status] ?? detail ?? fallback, status);
}

function detailOf(error: unknown): string | null {
  if (typeof error !== "object" || error === null || !("detail" in error)) return null;
  const { detail } = error;
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return null;
  const messages = detail.map((item: unknown) => (isMessage(item) ? item.msg : null)).filter(Boolean);
  return messages.length > 0 ? messages.join("; ") : null;
}

function isMessage(item: unknown): item is { msg: string } {
  return typeof item === "object" && item !== null && "msg" in item && typeof item.msg === "string";
}
