import { planKanbanQueue } from "./kanban_manager_policy.ts";
import assert from "node:assert/strict";
import test from "node:test";

const issue = (id, overrides = {}) => ({
  id,
  issueUrl: `https://github.com/bac luc-agent/agent-todo/issues/${id}`.replace(
    " ",
    "",
  ),
  status: "in progress",
  ...overrides,
});
const issueRepository = "bacluc-agent/agent-todo";

test("continues through human-only review blockers and processes later WIP", () => {
  const actions = planKanbanQueue(
    [
      issue(1, { status: "agent review", reviewDisposition: "human-only" }),
      issue(2, { status: "agent review", reviewDisposition: "implementable" }),
      issue(3),
    ],
    2,
    issueRepository,
  );

  assert.deepEqual(
    actions.map(({ kind, id }) => [kind, id]),
    [
      ["move-human-review", 1],
      ["dispatch-coordinator", 2],
      ["dispatch-coordinator", 3],
    ],
  );
});

test("dispatches implementable review fixes despite an open PR", () => {
  const [action] = planKanbanQueue(
    [
      issue(4, {
        status: "agent review",
        reviewDisposition: "implementable",
        hasOpenPullRequest: true,
      }),
    ],
    1,
    issueRepository,
  );

  assert.equal(action.kind, "dispatch-coordinator");
});

test("skips ordinary open-PR work and active agent duplicates", () => {
  const actions = planKanbanQueue(
    [
      issue(5, { hasOpenPullRequest: true }),
      issue(6, { activeRun: true }),
      issue(7, { agentRunning: true }),
    ],
    3,
    issueRepository,
  );

  assert.deepEqual(
    actions.map(({ kind }) => kind),
    ["skip", "skip", "skip"],
  );
});

test("consumes the dispatch cap while retaining the absolute issue URL", () => {
  const url = "https://github.com/bac-luc/agent-todo/issues/8";
  const actions = planKanbanQueue(
    [issue(8, { issueUrl: url }), issue(9)],
    1,
    "bac-luc/agent-todo",
  );

  assert.equal(actions[0].kind, "dispatch-coordinator");
  assert.equal(actions[0].issueUrl, url);
  assert.equal(actions[1].kind, "skip");
});

test("fails closed for malformed, relative, and mismatched issue identities", () => {
  const actions = planKanbanQueue(
    [
      issue(10, { issueUrl: "/issues/10" }),
      issue(11, {
        issueUrl: "https://github.com/bac-luc/agent-todo/issues/12",
      }),
      issue(13, {
        issueUrl: "https://gitlab.com/bac-luc/agent-todo/issues/13",
      }),
    ],
    3,
    issueRepository,
  );

  assert.deepEqual(
    actions.map(({ kind, reason }) => [kind, reason]),
    [
      ["skip", "invalid issue identity"],
      ["skip", "invalid issue identity"],
      ["skip", "invalid issue identity"],
    ],
  );
});

test("fails closed for unknown statuses", () => {
  const actions = planKanbanQueue(
    [issue(14, { status: "unknown" })],
    1,
    issueRepository,
  );

  assert.deepEqual(
    actions.map(({ kind, reason }) => [kind, reason]),
    [["skip", "unknown status"]],
  );
});

test("shares the cap between refiner and coordinator dispatches", () => {
  const actions = planKanbanQueue(
    [issue(15, { dispatchKind: "refiner" }), issue(16)],
    1,
    issueRepository,
  );

  assert.deepEqual(
    actions.map(({ kind, id }) => [kind, id]),
    [
      ["dispatch-refiner", 15],
      ["skip", 16],
    ],
  );
});

test("rejects issue URLs outside the configured issue repository", () => {
  const [action] = planKanbanQueue(
    [
      issue(17, {
        issueUrl: "https://github.com/other-owner/other-repo/issues/17",
      }),
    ],
    1,
    issueRepository,
  );

  assert.deepEqual(
    { kind: action.kind, reason: action.reason },
    { kind: "skip", reason: "invalid issue identity" },
  );
});
