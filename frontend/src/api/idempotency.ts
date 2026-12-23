const keys = new Map<string, string>();

/** Stable Idempotency-Key for one intent so retries cannot queue duplicate work. */
export function keyFor(intent: string): string {
  let key = keys.get(intent);
  if (!key) {
    key = crypto.randomUUID();
    keys.set(intent, key);
  }
  return key;
}
