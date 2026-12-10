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

async function waitForJob(account, pending, state, onProgress) {
  // Each poll is a short HTTP request. The worker keeps running after page close.
  for (let attempt = 0; attempt < 120; attempt += 1) {
    pending = { ...pending, jobId: state.job_id, status: state.status, error: state.error };
    localStorage.setItem(storageKey(account), JSON.stringify(pending));
    onProgress?.(state);
    if (state.status === "CANCELLED") {
      const current = getPendingSubmission(account);
      if (current?.key === pending.key) localStorage.removeItem(storageKey(account));
      throw new Error("This submission was cancelled. You can submit a new plan.");
    }
    if (state.status === "COMPLETED") return state.result;
    if (["FAILED", "PARTIAL_FAILED"].includes(state.status)) {
      throw new Error(state.error?.message || "Scheduling paused. Fix the problem, then retry the previous submission.");
    }
    if (attempt > 0) await new Promise((resolve) => setTimeout(resolve, 1500));
    const response = await fetch(`${API_BASE}/api/jobs/${pending.jobId}`, { credentials: "include" });
    const result = await response.json();
    if (!response.ok) throw new Error(schedulingError(result));
    state = result;
  }
  throw new Error("Scheduling is still pending. Use Retry previous submission to check again.");
}

export async function submitSchedule(account, path, payload, onProgress) {
  const storage = storageKey(account);
  const body = JSON.stringify(payload);
  let pending = getPendingSubmission(account);
  if (pending && (pending.path !== path || pending.body !== body)) {
    const response = await fetch(`${API_BASE}/schedule-operations/${encodeURIComponent(pending.key)}?operation_type=${operationTypes[pending.path]}`, { credentials: "include" });
    const state = response.ok ? await response.json() : null;
    if (!["COMPLETED", "CANCELLED"].includes(state?.status)) {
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
  let result = await response.json();
  if (!response.ok || (response.status !== 202 && result.error)) {
    // FastAPI validation failures happen before any business operation.
    if (response.status === 422) localStorage.removeItem(storage);
    throw new Error(schedulingError(result));
  }
  if (response.status === 202) result = await waitForJob(account, pending, result, onProgress);
  localStorage.removeItem(storage);
  return result;
}

export async function retryPendingSubmission(account) {
  const pending = getPendingSubmission(account);
  if (!pending) return Promise.resolve(null);
  if (pending.jobId && ["FAILED", "PARTIAL_FAILED"].includes(pending.status)) {
    const response = await fetch(`${API_BASE}/api/jobs/${pending.jobId}/retry`, {
      method: "POST", credentials: "include",
    });
    if (!response.ok) throw new Error(schedulingError(await response.json()));
  }
  const result = await submitSchedule(account, pending.path, JSON.parse(pending.body));
  // Keep the identity until the original editor consumes its result, so clicking
  // its still-visible Confirm button cannot create the same operation again.
  localStorage.setItem(storageKey(account), JSON.stringify({ ...pending, status: "COMPLETED" }));
  return result;
}


export async function cancelPendingSubmission(account, reviewed) {
  const pending = getPendingSubmission(account);
  if (!pending || pending.key !== reviewed.key || pending.body !== reviewed.body) {
    throw new Error("The submission changed. Review it again before cancelling.");
  }
  let jobId = pending.jobId;
  if (!jobId) {
    const response = await fetch(`${API_BASE}/schedule-operations/${encodeURIComponent(pending.key)}?operation_type=${operationTypes[pending.path]}`, { credentials: "include" });
    const state = await response.json();
    if (!response.ok) throw new Error(schedulingError(state));
    jobId = state.job_id;
  }
  if (!jobId) throw new Error("Could not identify the saved submission. Nothing was cancelled.");
  const response = await fetch(`${API_BASE}/api/jobs/${jobId}/cancel`, { method: "POST", credentials: "include" });
  const result = await response.json();
  if (!response.ok) throw new Error(schedulingError(result));
  if (result.status !== "CANCELLED") throw new Error("Cancellation was not confirmed. Refresh and try again.");
  if (getPendingSubmission(account)?.key === pending.key) localStorage.removeItem(storageKey(account));
  return result;
}
