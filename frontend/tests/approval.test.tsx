import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import ApprovalCard from "../components/ApprovalCard";
import type { Approval } from "../lib/api";

const renderedFields = vi.hoisted(() => ({ capture: false, props: [] as Array<Record<string, any>> }));
vi.mock("react/jsx-dev-runtime", async (importOriginal) => {
  const runtime = await importOriginal<typeof import("react/jsx-dev-runtime")>();
  return {
    ...runtime,
    jsxDEV: (type: any, props: any, ...rest: any[]) => {
      if (renderedFields.capture && (type === "input" || type === "textarea")) renderedFields.props.push(props);
      return (runtime.jsxDEV as any)(type, props, ...rest);
    },
  };
});

afterEach(cleanup);

function setup(args: Record<string, any>) {
  const onDecide = vi.fn();
  const approval: Approval = { interrupt_id: "i", tool_call_id: "c", name: "create_issue", args, description: "", allowed: [], response_schema: null, risk: null };
  render(<ApprovalCard approval={approval} index={0} onDecide={onDecide} busy={false} hotkeys={false} />);
  fireEvent.click(screen.getByRole("button", { name: /Edit/ }));
  return onDecide;
}

describe("approval edits", () => {
  it("preserves nulls and boolean values without edits", () => {
    const onDecide = setup({ title: "Test", labels: null, enabled: false, confirmed: true });
    fireEvent.click(screen.getByRole("button", { name: /Run with these changes/ }));
    expect(onDecide).toHaveBeenCalledWith({ type: "edit", edited_action: { name: "create_issue", args: { title: "Test", labels: null, enabled: false, confirmed: true } } });
  });

  it("allows editing optional lists and toggling booleans", () => {
    const onDecide = setup({ title: "Test", labels: null, enabled: true });
    fireEvent.change(screen.getByLabelText("labels"), { target: { value: "bug, needs review" } });
    fireEvent.click(screen.getByLabelText("enabled"));
    fireEvent.click(screen.getByRole("button", { name: /Run with these changes/ }));
    expect(onDecide).toHaveBeenCalledWith({ type: "edit", edited_action: { name: "create_issue", args: { title: "Test", labels: ["bug", "needs review"], enabled: false } } });
  });
});

it("keeps an existing list typed as a list after editing", () => {
  const onDecide = setup({ title: "Test", labels: ["bug"] });
  fireEvent.change(screen.getByLabelText("labels"), { target: { value: "bug, new label, " } });
  fireEvent.click(screen.getByRole("button", { name: /Run with these changes/ }));
  expect(onDecide.mock.calls[0][0].edited_action.args.labels).toEqual(["bug", "new label"]);
});

it("renders runbook citations embedded in the proposed action", () => {
  const approval: Approval = {
    interrupt_id: "cited", tool_call_id: "c", name: "assign", args: { number: 4, assignees: ["maintainer"] },
    description: "", allowed: [], response_schema: null, risk: null,
    citations: [{ id: "2", title: "Reviewer checklist", source: "docs/runbooks/reviewer-checklist.md" }],
  };
  render(<ApprovalCard approval={approval} index={0} onDecide={vi.fn()} busy={false} hotkeys={false} />);
  expect(screen.getByLabelText("Runbook citations").textContent).toContain("[S2]");
  expect(screen.getByLabelText("Runbook citations").textContent).toContain("Reviewer checklist");
  expect(screen.getByLabelText("Runbook citations").textContent).toContain("docs/runbooks/reviewer-checklist.md");
});

it("resets an edit when switching approvals with different fields", () => {
  const onDecide = vi.fn();
  const approval: Approval = { interrupt_id: "old", tool_call_id: "c1", name: "create_issue", args: { title: "Old" }, description: "", allowed: [], response_schema: null, risk: null };
  const { rerender } = render(<ApprovalCard approval={approval} index={0} onDecide={onDecide} busy={false} hotkeys={false} />);
  fireEvent.click(screen.getByRole("button", { name: /Edit/ }));
  fireEvent.change(screen.getByLabelText("title"), { target: { value: "Unsaved" } });
  const next = { ...approval, interrupt_id: "new", tool_call_id: "c2", args: { enabled: true, description: "New approval", body: "A long description. ".repeat(4) } };
  renderedFields.props = [];
  renderedFields.capture = true;
  rerender(<ApprovalCard approval={next} index={1} onDecide={onDecide} busy={false} hotkeys={false} />);
  renderedFields.capture = false;
  // The first render for the new approval precedes the reset effect and still
  // has the old draft. Every field must nevertheless stay controlled.
  expect(renderedFields.props.find((p) => p.type === "checkbox")?.checked).toBe(false);
  expect(renderedFields.props.find((p) => p.type === "text")?.value).toBe("");
  expect(renderedFields.props.find((p) => p.className?.includes("min-h-32"))?.value).toBe("");
  expect(screen.queryByRole("button", { name: /Run with these changes/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Edit/ }));
  expect((screen.getByLabelText("enabled") as HTMLInputElement).checked).toBe(true);
  expect((screen.getByLabelText("description") as HTMLInputElement).value).toBe("New approval");
  fireEvent.click(screen.getByRole("button", { name: /Run with these changes/ }));
  expect(onDecide).toHaveBeenCalledWith({ type: "edit", edited_action: { name: "create_issue", args: next.args } });
});
