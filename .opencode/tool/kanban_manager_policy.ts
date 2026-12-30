import { tool } from "@opencode-ai/plugin";

export type ReviewDisposition = "implementable" | "human-only";
export type KanbanCandidateStatus =
  | "backlog"
  | "prioritized"
  | "refined"
  | "in progress"
  | "agent review"
  | "human review";

export type KanbanDispatchKind = "coordinator" | "refiner";

export type KanbanCandidate = {
  id: number | string;
  issueUrl: string;
  status: KanbanCandidateStatus;
  hasOpenPullRequest?: boolean;
  activeRun?: boolean;
  agentRunning?: boolean;
  reviewDisposition?: ReviewDisposition;
  dispatchKind?: KanbanDispatchKind;
};

export type KanbanActionKind =
  "dispatch-coordinator" | "dispatch-refiner" | "move-human-review" | "skip";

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

const canonicalIssueUrl =
  /^https:\/\/github\.com\/([^/]+)\/([^/]+)\/issues\/(\d+)$/;

const isValidIdentity = (
  candidate: KanbanCandidate,
  issueRepository: string,
): boolean => {
  const match = canonicalIssueUrl.exec(candidate.issueUrl);
  const id = String(candidate.id);
  return (
    match !== null &&
    `${match[1]}/${match[2]}`.toLowerCase() === issueRepository.toLowerCase() &&
    Number(id) > 0 &&
    String(Number(id)) === id &&
    match[3] === id
  );
};

const skip = (candidate: KanbanCandidate, reason: string): KanbanAction => ({
  kind: "skip",
  id: candidate.id,
  issueUrl: candidate.issueUrl,
  reason,
});

export function planKanbanQueue(
  candidates: readonly KanbanCandidate[],
  dispatchCap: number,
  issueRepository: string,
): KanbanAction[] {
  const actions: KanbanAction[] = [];
  let dispatches = 0;
  const ordered = candidates
    .map((candidate, index) => ({
      candidate,
      index,
      order: statusOrder.indexOf(candidate.status),
    }))
    .sort((a, b) => {
      if (a.order === -1 || b.order === -1) return a.index - b.index;
      return a.order - b.order || a.index - b.index;
    });

  for (const { candidate, order } of ordered) {
    if (order === -1) {
      actions.push(skip(candidate, "unknown status"));
      continue;
    }
    if (!isValidIdentity(candidate, issueRepository)) {
      actions.push(skip(candidate, "invalid issue identity"));
      continue;
    }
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
    const dispatchKind = reviewFix
      ? "coordinator"
      : (candidate.dispatchKind ?? "coordinator");
    if (dispatches >= Math.max(0, dispatchCap)) {
      actions.push(skip(candidate, "dispatch cap reached"));
      continue;
    }
    actions.push({
      kind:
        dispatchKind === "refiner"
          ? "dispatch-refiner"
          : "dispatch-coordinator",
      id: candidate.id,
      issueUrl: candidate.issueUrl,
      reason: reviewFix
        ? "implementable review fix"
        : dispatchKind === "refiner"
          ? "refiner queue candidate"
          : "queue candidate",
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
      .array(
        tool.schema.object({
          id: tool.schema.union([
            tool.schema.number().int().positive(),
            tool.schema.string().regex(/^\d+$/),
          ]),
          issueUrl: tool.schema.string(),
          status: tool.schema.enum([
            "backlog",
            "prioritized",
            "refined",
            "in progress",
            "agent review",
            "human review",
          ]),
          hasOpenPullRequest: tool.schema.boolean().optional(),
          activeRun: tool.schema.boolean().optional(),
          agentRunning: tool.schema.boolean().optional(),
          reviewDisposition: tool.schema
            .enum(["implementable", "human-only"])
            .optional(),
          dispatchKind: tool.schema.enum(["coordinator", "refiner"]).optional(),
        }),
      )
      .describe("JSON Kanban candidates"),
    dispatchCap: tool.schema
      .number()
      .describe("Maximum coordinator and refiner dispatches"),
    issueRepository: tool.schema
      .string()
      .describe("Configured repository containing the tracked issues"),
  },
  async execute(args) {
    return JSON.stringify(
      planKanbanQueue(args.candidates, args.dispatchCap, args.issueRepository),
    );
  },
});
