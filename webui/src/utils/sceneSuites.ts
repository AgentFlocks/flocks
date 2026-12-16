/** Local mutations must refresh navigation even when the SSE connection is down. */
export const SCENE_SUITES_CHANGED_EVENT = 'flocks:scene-suites-changed';

export function sceneSuiteErrorMessage(error: unknown, fallback: string): string {
  if (error && typeof error === 'object' && 'response' in error) {
    const data = (error as { response?: { data?: { detail?: unknown; message?: unknown } } }).response?.data;
    const detail = data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') {
      return detail.message;
    }
    // The server's own error shape: { "error": ..., "message": ... }. It is
    // what tells the operator why an install was refused (a suite that needs
    // its licence renewed, say); the transport's "status code 422" does not.
    if (typeof data?.message === 'string' && data.message.trim()) return data.message;
    // A route that refuses with { code, message } has it wrapped the same way.
    const wrapped = data?.message;
    if (wrapped && typeof wrapped === 'object' && 'message' in wrapped && typeof wrapped.message === 'string' && wrapped.message.trim()) {
      return wrapped.message;
    }
  }
  return error instanceof Error && error.message ? error.message : fallback;
}

/** The code of a scene route's structured refusal (`{ code, message }`), from a request or a stream. */
export function sceneSuiteErrorCode(error: unknown): string | null {
  if (!error || typeof error !== 'object') return null;
  // A stream keeps the refusal as `detail`; a request has it under `message` (the service's handler)
  // or `detail` (plain FastAPI).
  const data = (error as { response?: { data?: { message?: unknown; detail?: unknown } } }).response?.data;
  for (const value of [(error as { detail?: unknown }).detail, data?.message, data?.detail]) {
    if (value && typeof value === 'object' && typeof (value as { code?: unknown }).code === 'string') {
      return (value as { code: string }).code;
    }
  }
  return null;
}
