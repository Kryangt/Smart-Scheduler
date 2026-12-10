import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import RetrySubmissionReview from "./RetrySubmissionReview";
afterEach(cleanup);
const pending = {status: "FAILED", error: {message: "Invalid deadline"}, body: JSON.stringify({structured_tasks: [{title: "Review robotics", deadline: "December 17, 2026", estimated_duration_minutes: 120}]})};
test("preview shows original task and error; only explicit retry invokes action", () => {
  const onConfirm = vi.fn(); const onClose = vi.fn();
  render(<RetrySubmissionReview pending={pending} onConfirm={onConfirm} onClose={onClose}/>);
  expect(screen.getByText("Review robotics")).toBeInTheDocument();
  expect(screen.getByText("Deadline: December 17, 2026")).toBeInTheDocument();
  expect(screen.getByText("Duration: 120 minutes")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Invalid deadline");
  expect(onConfirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Not now"));
  expect(onClose).toHaveBeenCalledOnce();
  expect(onConfirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Retry these tasks"));
  expect(onConfirm).toHaveBeenCalledOnce();
});
test("unreadable saved payload cannot be retried", () => {
  render(<RetrySubmissionReview pending={{body: "bad json"}}/>);
  expect(screen.getByText("Retry these tasks")).toBeDisabled();
});


test("give up is an explicit separate action from retry", () => {
  const onCancel = vi.fn(); const onConfirm = vi.fn();
  render(<RetrySubmissionReview pending={pending} onCancel={onCancel} onConfirm={onConfirm}/>);
  expect(onCancel).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Give up this schedule"));
  expect(onCancel).toHaveBeenCalledOnce();
  expect(onConfirm).not.toHaveBeenCalled();
});
