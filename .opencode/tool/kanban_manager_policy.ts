import { tool } from "@opencode-ai/plugin";

export type ReviewDisposition = "implementable" | "human-only";
export type KanbanCandidateStatus =
  | "backlog"
  | "prioritized"
  | "refined"
  | "in progress"
  | "agent review"
  | "human review";

export type KanbanCandidate = {
  id: number | string;
  issueUrl: string;
  status: KanbanCandidateStatus;
  hasOpenPullRequest?: boolean;
  activeRun?: boolean;
  agentRunning?: boolean;
  reviewDisposition?: ReviewDisposition;
};

export type KanbanActionKind =
  "dispatch-coordinator" | "move-human-review" | "skip";

export type KanbanAction = {
  kind: KanbanActionKind;
  id: KanbanCandidate["id"];
  issueUrl: string;
  reason?: string;
};

const statusOrder: KanbanCandidateStatus[] = [
  "agent review",
  "in progress",
  "prioritized",
  "refined",
  "backlog",
  "human review",
];

const skip = (candidate: KanbanCandidate, reason: string): KanbanAction => ({
  kind: "skip",
  id: candidate.id,
  issueUrl: candidate.issueUrl,
  reason,
});

export function planKanbanQueue(
  candidates: readonly KanbanCandidate[],
  dispatchCap: number,
): KanbanAction[] {
  const actions: KanbanAction[] = [];
  let dispatches = 0;
  const ordered = candidates
    .map((candidate, index) => ({
      candidate,
      index,
      order: statusOrder.indexOf(candidate.status),
    }))
    .sort((a, b) => a.order - b.order || a.index - b.index);

  for (const { candidate } of ordered) {
    if (candidate.status === "human review") {
      actions.push(skip(candidate, "human review is terminal for this run"));
      continue;
    }
    if (candidate.activeRun) {
      actions.push(skip(candidate, "an active run already exists"));
      continue;
    }
    if (candidate.agentRunning) {
      actions.push(skip(candidate, "agent-running deduplication"));
      continue;
    }
    if (
      candidate.status === "agent review" &&
      candidate.reviewDisposition === "human-only"
    ) {
      actions.push({
        kind: "move-human-review",
        id: candidate.id,
        issueUrl: candidate.issueUrl,
        reason: "unanswered review comments require human judgment",
      });
      continue;
    }
    const reviewFix =
      candidate.status === "agent review" &&
      candidate.reviewDisposition === "implementable";
    if (!reviewFix && candidate.hasOpenPullRequest) {
      actions.push(skip(candidate, "ordinary open-PR deduplication"));
      continue;
    }
    if (dispatches >= Math.max(0, dispatchCap)) {
      actions.push(skip(candidate, "dispatch cap reached"));
      continue;
    }
    actions.push({
      kind: "dispatch-coordinator",
      id: candidate.id,
      issueUrl: candidate.issueUrl,
      reason: reviewFix ? "implementable review fix" : "queue candidate",
    });
    dispatches += 1;
  }
  return actions;
}

export default tool({
  description:
    "Plan safe Kanban coordinator dispatches and status transitions.",
  args: {
    candidates: tool.schema
      .array(tool.schema.any())
      .describe("JSON Kanban candidates"),
    dispatchCap: tool.schema
      .number()
      .describe("Maximum coordinator dispatches"),
  },
  async execute(args) {
    return JSON.stringify(
      planKanbanQueue(args.candidates as KanbanCandidate[], args.dispatchCap),
    );
  },
});
