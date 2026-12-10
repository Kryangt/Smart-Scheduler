export default function RetrySubmissionReview({ pending, busy, onConfirm, onClose, onCancel }) {
  let payload;
  try { payload = JSON.parse(pending.body); } catch { payload = null; }
  const tasks = payload?.structured_tasks ?? payload?.tasks ?? (payload ? [payload] : []);
  return <div className="modal-backdrop"><section className="edit-modal" role="dialog" aria-modal="true" aria-labelledby="retry-title" style={{ maxHeight: "80vh", overflowY: "auto" }}>
    <h2 id="retry-title">Review previous submission</h2>
    <p>Review the saved submission below. You can retry it or give up a failed schedule to allow new submissions. Giving up does not delete events already written to Google Calendar.</p>
    <p>Status: {pending.status ?? "Unknown"}</p>
    {pending.error?.message && <p role="alert">{pending.error.message}</p>}
    {!tasks.length && <p>The saved tasks could not be read. Retry is unavailable.</p>}
    <ul>{tasks.map((task, index) => <li key={index} style={{ marginBottom: "12px" }}>
      <strong>{task.title ?? task.summary ?? "Untitled task"}</strong>
      <div>Deadline: {task.deadline ?? task.start ?? "Not specified"}</div>
      <div>Duration: {task.estimated_duration_minutes != null ? `${task.estimated_duration_minutes} minutes` : task.estimated_duration != null ? `${task.estimated_duration} hours` : "Not specified"}</div>
    </li>)}</ul>
    <div className="modal-actions"><button className="secondary-button" disabled={busy} onClick={onClose}>Not now</button><button className="secondary-button" disabled={busy} onClick={onCancel}>Give up this schedule</button><button className="primary-button" disabled={busy || !tasks.length} onClick={onConfirm}>{busy ? "Working…" : "Retry these tasks"}</button></div>
    <p>Not now leaves the submission unchanged.</p>
  </section></div>;
}
