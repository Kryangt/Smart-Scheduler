function schedulingError(data) {
  if (Array.isArray(data.detail)) {
    return data.detail.map((error) => `${(error.loc ?? []).filter((part) => part !== "body").join(".")}: ${error.msg}`).join("; ");
  }
  return typeof data.detail === "string" ? data.detail : typeof data.error === "string" ? data.error : "Scheduling failed";
}

// One unresolved submission per account. Never overwrite its original payload.
const API_BASE = import.meta.env.VITE_API_BASE;
const operationTypes = {
  "/scheduledtasks": "schedule_tasks_api",
  "/task-confirmation": "confirm_tasks_api",
  "/events": "create_event_api",
};
const storageKey = (account) => `schedule-submission:${API_BASE}:${account}`;

export function getPendingSubmission(account) {
  return JSON.parse(localStorage.getItem(storageKey(account)) || "null");
}

export async function submitSchedule(account, path, payload) {
  const storage = storageKey(account);
  const body = JSON.stringify(payload);
  let pending = getPendingSubmission(account);
  if (pending && (pending.path !== path || pending.body !== body)) {
    const response = await fetch(`${API_BASE}/schedule-operations/${encodeURIComponent(pending.key)}?operation_type=${operationTypes[pending.path]}`, { credentials: "include" });
    const state = response.ok ? await response.json() : null;
    if (state?.status !== "COMPLETED") {
      throw new Error("Your previous submission is unresolved. Retry it before submitting a changed plan.");
    }
    localStorage.removeItem(storage);
    pending = null;
  }
  pending ??= { key: crypto.randomUUID(), path, body };
  localStorage.setItem(storage, JSON.stringify(pending));
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST", credentials: "include",
    headers: { "Content-Type": "application/json", "Idempotency-Key": pending.key },
    body: pending.body,
  });
  const result = await response.json();
  if (!response.ok || result.error) {
    // FastAPI validation failures happen before any business operation.
    if (response.status === 422) localStorage.removeItem(storage);
    throw new Error(schedulingError(result));
  }
  localStorage.removeItem(storage);
  return result;
}

export async function retryPendingSubmission(account) {
  const pending = getPendingSubmission(account);
  if (!pending) return Promise.resolve(null);
  const result = await submitSchedule(account, pending.path, JSON.parse(pending.body));
  // Keep the identity until the original editor consumes its result, so clicking
  // its still-visible Confirm button cannot create the same operation again.
  localStorage.setItem(storageKey(account), JSON.stringify({ ...pending, status: "COMPLETED" }));
  return result;
}
