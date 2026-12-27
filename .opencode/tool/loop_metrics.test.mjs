import loopMetrics, { computeMetrics, emitMetrics } from "./loop_metrics.ts";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const mkCtx = () => {
  const worktree = mkdtempSync(join(tmpdir(), "loop-metrics-"));
  return { worktree, directory: worktree };
};

test("computeMetrics calculates convergence rate and token cost", () => {
  const m = computeMetrics(10, 2, "success", 0.05);
  assert.equal(m.steps, 10);
  assert.equal(m.tokenCostPerStep, 0.05);
  assert.equal(m.convergenceRate, 5); // 10 / 2
  assert.equal(m.failureMode, "success");
  assert.ok(m.terminatedAt);
});

test("emitMetrics writes summary and JSON artifact", () => {
  const ctx = mkCtx();
  const summaryPath = join(ctx.worktree, "summary.md");
  const artifactPath = join(ctx.worktree, "metrics.json");
  const m = computeMetrics(3, 1, "timeout");
  const res = emitMetrics(m, summaryPath, artifactPath);
  assert.ok(res.summary.includes("timeout"));
  assert.ok(res.artifact.includes("metrics.json"));
  assert.ok(readFileSync(summaryPath, "utf8").includes("timeout"));
  const json = JSON.parse(readFileSync(artifactPath, "utf8"));
  assert.equal(json.steps, 3);
  assert.equal(json.failureMode, "timeout");
  rmSync(ctx.worktree, { recursive: true, force: true });
});

test("tool execute returns metrics string", async () => {
  const ctx = mkCtx();
  const res = await loopMetrics.execute(
    {
      steps: 5,
      progressDelta: 1,
      failureMode: "max-steps",
      tokenEstimate: 0.01,
      summaryPath: join(ctx.worktree, "summary.md"),
      artifactPath: join(ctx.worktree, "metrics.json"),
    },
    ctx,
  );
  assert.ok(typeof res === "string");
  assert.ok(res.includes("max-steps"));
  assert.ok(res.includes("metrics.json"));
  assert.ok(
    readFileSync(join(ctx.worktree, "summary.md"), "utf8").includes(
      "max-steps",
    ),
  );
  assert.equal(
    JSON.parse(readFileSync(join(ctx.worktree, "metrics.json"), "utf8")).steps,
    5,
  );
  rmSync(ctx.worktree, { recursive: true, force: true });
});

test("tool execute rejects relative traversal paths without writing outside the worktree", async () => {
  const ctx = mkCtx();
  const outside = join(ctx.worktree, "..", "loop-metrics-outside.json");
  await assert.rejects(
    loopMetrics.execute(
      {
        steps: 1,
        progressDelta: 1,
        summaryPath: "../loop-metrics-outside.md",
        artifactPath: "metrics.json",
      },
      ctx,
    ),
    /summaryPath must be inside the worktree/,
  );
  assert.equal(existsSync(outside.replace(".json", ".md")), false);
  assert.equal(existsSync(join(ctx.worktree, "metrics.json")), false);
  rmSync(ctx.worktree, { recursive: true, force: true });
});

test("tool execute rejects absolute paths outside the worktree without creating them", async () => {
  const ctx = mkCtx();
  const suffix = `${Date.now()}-${Math.random()}`;
  const outsideSummary = join(tmpdir(), `loop-metrics-outside-${suffix}.md`);
  const outsideArtifact = join(tmpdir(), `loop-metrics-outside-${suffix}.json`);
  await assert.rejects(
    loopMetrics.execute(
      {
        steps: 1,
        progressDelta: 1,
        summaryPath: outsideSummary,
        artifactPath: "metrics.json",
      },
      ctx,
    ),
    /summaryPath must be inside the worktree/,
  );
  await assert.rejects(
    loopMetrics.execute(
      {
        steps: 1,
        progressDelta: 1,
        summaryPath: "summary.md",
        artifactPath: outsideArtifact,
      },
      ctx,
    ),
    /artifactPath must be inside the worktree/,
  );
  assert.equal(existsSync(outsideSummary), false);
  assert.equal(existsSync(outsideArtifact), false);
  rmSync(ctx.worktree, { recursive: true, force: true });
});
