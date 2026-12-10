import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { submitSchedule, cancelPendingSubmission, retryPendingSubmission, getPendingSubmission } from "./scheduleSubmission";

beforeEach(() => { localStorage.clear(); global.fetch = vi.fn(); });
afterEach(() => vi.useRealTimers());
const ok = (data) => ({ ok: true, json: async () => data });

test("lost response retries with original key and clears pending on success", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  const body = { tasks: [{ title: "A" }] };
  await expect(submitSchedule("alice", "/scheduledtasks", body)).rejects.toThrow();
  const key = getPendingSubmission("alice").key;
  fetch.mockResolvedValueOnce(ok({ schedule: {} }));
  await submitSchedule("alice", "/scheduledtasks", body);
  expect(fetch.mock.calls[1][1].headers["Idempotency-Key"]).toBe(key);
  expect(getPendingSubmission("alice")).toBeNull();
});

test("changed draft preserves unresolved submission", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [1] })).rejects.toThrow();
  const old = getPendingSubmission("alice");
  fetch.mockResolvedValueOnce(ok({ status: "PROCESSING" }));
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [2] })).rejects.toThrow("previous submission");
  expect(getPendingSubmission("alice")).toEqual(old);
  expect(getPendingSubmission("bob")).toBeNull();
});

test("changed draft receives new key after old operation completed", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [1] })).rejects.toThrow();
  const oldKey = getPendingSubmission("alice").key;
  fetch.mockResolvedValueOnce(ok({ status: "COMPLETED" })).mockResolvedValueOnce(ok({}));
  await submitSchedule("alice", "/scheduledtasks", { tasks: [2] });
  expect(fetch.mock.calls[2][1].headers["Idempotency-Key"]).not.toBe(oldKey);
});

test("retry after reload keeps identity for the original editor", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [1] })).rejects.toThrow();
  const key = getPendingSubmission("alice").key;
  fetch.mockResolvedValue(ok({}));
  await retryPendingSubmission("alice");
  await submitSchedule("alice", "/scheduledtasks", { tasks: [1] });
  expect(fetch.mock.calls[2][1].headers["Idempotency-Key"]).toBe(key);
});

test("202 is polled and only COMPLETED clears the saved submission", async () => {
  vi.useFakeTimers();
  fetch.mockResolvedValueOnce({ ...ok({ job_id: 10, status: "QUEUED" }), status: 202 })
    .mockResolvedValueOnce(ok({ job_id: 10, status: "PENDING_SYNC", succeeded: 1, total: 2 }))
    .mockResolvedValueOnce(ok({ job_id: 10, status: "COMPLETED", result: { schedule: { scheduled: [1] } } }));
  const progress = vi.fn();
  const submission = submitSchedule("alice", "/scheduledtasks", { tasks: [] }, progress);
  await vi.advanceTimersByTimeAsync(0);
  expect(getPendingSubmission("alice").jobId).toBe(10);
  expect(getPendingSubmission("alice").status).toBe("PENDING_SYNC");
  await vi.advanceTimersByTimeAsync(1500);
  expect(await submission).toEqual({ schedule: { scheduled: [1] } });
  expect(getPendingSubmission("alice")).toBeNull();
  expect(fetch.mock.calls[1][0]).toMatch(/\/api\/jobs\/10$/);
});

test("polling failure keeps the original key and job id for recovery", async () => {
  fetch.mockResolvedValueOnce({ ...ok({ job_id: 10, status: "QUEUED" }), status: 202 })
    .mockRejectedValueOnce(new Error("offline"));
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [] })).rejects.toThrow("offline");
  expect(getPendingSubmission("alice").jobId).toBe(10);
  expect(getPendingSubmission("alice").key).toBeTruthy();
});

test("paused job is retained and explicitly retried without a new key", async () => {
  fetch.mockResolvedValueOnce({ ...ok({ job_id: 10, status: "PARTIAL_FAILED", error: { message: "permission" } }), status: 202 });
  await expect(submitSchedule("alice", "/scheduledtasks", { tasks: [] })).rejects.toThrow("permission");
  const key = getPendingSubmission("alice").key;
  fetch.mockResolvedValueOnce(ok({ job_id: 10, status: "PENDING_SYNC" }))
    .mockResolvedValueOnce({ ...ok({ job_id: 10, status: "PENDING_SYNC" }), status: 202 })
    .mockResolvedValueOnce(ok({ job_id: 10, status: "COMPLETED", result: { done: true } }));
  expect(await retryPendingSubmission("alice")).toEqual({ done: true });
  expect(fetch.mock.calls[1][0]).toMatch(/\/api\/jobs\/10\/retry$/);
  expect(fetch.mock.calls[2][1].headers["Idempotency-Key"]).toBe(key);
});


test("give up clears pending only after confirmed server cancellation", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  await expect(submitSchedule("alice", "/scheduledtasks", {tasks: [{title: "old"}]})).rejects.toThrow();
  const pending = getPendingSubmission("alice");
  fetch.mockResolvedValueOnce(ok({job_id: 42, status: "FAILED"}));
  fetch.mockResolvedValueOnce(ok({status: "CANCELLED"}));
  await cancelPendingSubmission("alice", pending);
  expect(fetch.mock.calls[2][0]).toContain("/api/jobs/42/cancel");
  expect(getPendingSubmission("alice")).toBeNull();
});

test("failed cancellation retains pending submission", async () => {
  fetch.mockRejectedValueOnce(new Error("network"));
  await expect(submitSchedule("alice", "/scheduledtasks", {tasks: []})).rejects.toThrow();
  const pending = getPendingSubmission("alice");
  fetch.mockResolvedValueOnce(ok({job_id: 42}));
  fetch.mockResolvedValueOnce({ok: false, json: async () => ({detail: "Still running"})});
  await expect(cancelPendingSubmission("alice", pending)).rejects.toThrow("Still running");
  expect(getPendingSubmission("alice")).toEqual(pending);
});
