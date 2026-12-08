export type RequestSnapshot = {
  version: number;
  truncated?: boolean;
  redacted?: boolean;
  payload: { messages?: Array<Record<string, unknown>>; tools?: unknown[] | null; options?: Record<string, unknown> };
};
export function requestSnapshot(input: unknown): RequestSnapshot | null {
  if (!input || typeof input !== "object") return null;
  const v = input as RequestSnapshot;
  return v.version === 1 && v.payload && typeof v.payload === "object" ? v : null;
}
export function requestSections(input: RequestSnapshot) {
  const messages = Array.isArray(input.payload.messages) ? input.payload.messages : [];
  return {
    prompts: messages.filter(m => m.role === "system" || m.role === "developer"),
    context: messages.filter(m => m.role !== "system" && m.role !== "developer"),
    tools: Array.isArray(input.payload.tools) ? input.payload.tools : [],
    options: input.payload.options ?? {},
  };
}
/** Compare ordered snapshots; retain before/after, not an inferred semantic diff. */
export function sequenceChange(before: unknown[], after: unknown[]) {
  const equal = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  let prefix = 0, suffix = 0;
  while (prefix < Math.min(before.length, after.length) && equal(before[prefix], after[prefix])) prefix++;
  while (suffix < Math.min(before.length, after.length) - prefix && equal(before[before.length - suffix - 1], after[after.length - suffix - 1])) suffix++;
  return { unchanged: prefix + suffix, before: before.slice(prefix, before.length - suffix), after: after.slice(prefix, after.length - suffix) };
}
