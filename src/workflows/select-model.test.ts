import {
  filterDenied,
  finalizeOpencodeModel,
  isDenied,
  parseDenyPatterns,
  resolveRequestedModel,
  selectModel,
  selectOpencodeModel,
} from "./select-model.ts";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const denyListPath = path.resolve("scripts/model-deny-list.txt");
const denyText = readFileSync(denyListPath, "utf8");
const patterns = parseDenyPatterns(denyText);

test("deny list has no blank lines and compiles as regex", () => {
  const lines = denyText.split(/\r?\n/);
  if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  assert.ok(lines.length > 0);
  for (const line of lines) {
    assert.notEqual(line.trim(), "");
    assert.doesNotThrow(() => new RegExp(line));
  }
});

test("comment lines contain no pipe", () => {
  for (const line of denyText.split(/\r?\n/)) {
    if (line.trimStart().startsWith("#")) {
      assert.equal(line.includes("|"), false);
    }
  }
});

test("denies every gpt-6-luna variant", () => {
  for (const model of [
    "openai/gpt-6-luna",
    "openai/gpt-6-luna-fast",
    "openai/gpt-6-luna-preview",
    "opencode-go-openai/gpt-6-luna",
    "opencode-go-openai-2/gpt-6-luna",
  ]) {
    assert.equal(
      isDenied(model, patterns),
      true,
      `${model} must be deny-listed`,
    );
  }
});

test("keeps gpt-5.6-luna", () => {
  for (const model of [
    "openai/gpt-5.6-luna",
    "opencode-go-openai/gpt-5.6-luna",
  ]) {
    assert.equal(isDenied(model, patterns), false, `${model} must be kept`);
  }
});

test("denies recursive/flint-v1.0 and keeps neighboring models", () => {
  for (const model of [
    "openrouter/recursive/flint-v1.0:free",
    "openrouter/recursive/flint-v1.0",
  ]) {
    assert.equal(
      isDenied(model, patterns),
      true,
      `${model} must be deny-listed`,
    );
  }
  for (const model of [
    "openrouter/recursive/flint-v1.01:free",
    "openrouter/recursive/flint-v1.0-preview:free",
    "openrouter/recursive/flint-v1.1:free",
    "openrouter/other/flint-v1.0:free",
  ]) {
    assert.equal(isDenied(model, patterns), false, `${model} must be kept`);
  }
});

test("parseDenyPatterns rejects blank lines and invalid regex", () => {
  assert.throws(() => parseDenyPatterns("a\n\nb\n"), /blank/);
  assert.throws(() => parseDenyPatterns("(\n"), /invalid/);
});

test("filterDenied removes matching models", () => {
  const filtered = filterDenied(
    ["openai/gpt-6-luna", "opencode/big-pickle"],
    patterns,
  );
  assert.deepEqual(filtered, ["opencode/big-pickle"]);
});

test("hourly selection prefers qwen flash then big-pickle then free", () => {
  const result = selectModel({
    mode: "hourly",
    availableModels: [
      "opencode/big-pickle",
      "opencode-go-openai/qwen3.8-flash",
      "openrouter/foo:free",
    ],
    denyPatterns: patterns,
    hasOpencodeGoKey: true,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: true,
    hasOpenaiAuth: false,
  });
  assert.deepEqual(result, {
    model: "opencode-go-openai/qwen3.8-flash",
    source: "preferred list",
  });
});

test("hourly selection falls back to deny-list filtered last resort", () => {
  const result = selectModel({
    mode: "hourly",
    availableModels: ["openai/gpt-6-luna", "openai/gpt-5.6-luna"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: false,
    hasOpenaiAuth: false,
  });
  assert.deepEqual(result, {
    model: "openai/gpt-5.6-luna",
    source: "last resort (deny-list filtered)",
  });
});

test("refine selection skips openai models (no auth gate in refine) and uses keyed free fallback", () => {
  const result = selectModel({
    mode: "refine",
    availableModels: ["openai/gpt-5.6-luna", "openrouter/foo:free"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: true,
    hasOpenaiAuth: false,
  });
  assert.deepEqual(result, {
    model: "openrouter/foo:free",
    source: "preferred list",
  });
});

test("opencode selection falls back to deny-list filtered model when no keyed candidate matches", () => {
  const result = selectModel({
    mode: "opencode",
    availableModels: ["openrouter/foo:free"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: false,
    hasOpenaiAuth: false,
  });
  assert.deepEqual(result, {
    model: "openrouter/foo:free",
    source: "last resort (deny-list filtered)",
  });
});

test("opencode select uses requested openai model when auth present", () => {
  const result = selectOpencodeModel({
    availableModels: ["openai/gpt-5.6-luna", "opencode/big-pickle"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: false,
    hasOpenaiAuth: true,
    requested: "openai/gpt-5.6-luna",
  });
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.equal(result.value.model, "openai/gpt-5.6-luna");
    assert.equal(result.value.resolution, "openai-auth");
  }
});

test("opencode select rejects requested openai model without auth", () => {
  const result = selectOpencodeModel({
    availableModels: ["openai/gpt-5.6-luna", "opencode/big-pickle"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: false,
    hasOpenaiAuth: false,
    requested: "openai/gpt-5.6-luna",
  });
  assert.equal(result.ok, false);
  if (!result.ok) assert.equal(result.exitCode, 1);
});

test("opencode select falls back when requested model is deny-listed", () => {
  const result = selectOpencodeModel({
    availableModels: ["openai/gpt-6-luna", "opencode/big-pickle"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: false,
    hasOpenaiAuth: true,
    requested: "openai/gpt-6-luna",
  });
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.equal(result.value.model, "opencode/big-pickle");
    assert.equal(result.value.source, "fallback: deny-listed requested model");
  }
});

test("resolveRequestedModel handles exact, alias, suffix, ambiguous, unavailable", () => {
  const available = [
    "opencode-go-openai/qwen3.8-flash",
    "openrouter/foo/bar-model:free",
    "openrouter/baz/bar-model:free",
  ];
  assert.deepEqual(
    resolveRequestedModel("opencode-go-openai/qwen3.8-flash", available),
    {
      status: "available",
      model: "opencode-go-openai/qwen3.8-flash",
    },
  );
  assert.deepEqual(resolveRequestedModel("qwen-3.8-flash", available), {
    status: "available",
    model: "opencode-go-openai/qwen3.8-flash",
  });
  assert.deepEqual(
    resolveRequestedModel("bar-model-free", ["openrouter/foo/bar-model:free"]),
    {
      status: "available",
      model: "openrouter/foo/bar-model:free",
    },
  );
  const ambiguous = resolveRequestedModel("bar-model-free", available);
  assert.equal(ambiguous.status, "ambiguous");
  assert.deepEqual(resolveRequestedModel("missing", available), {
    status: "unavailable",
  });
});

test("finalizeOpencodeModel falls back on discovery failure or unusable model", () => {
  const common = {
    availableModels: ["opencode/big-pickle", "openrouter/foo:free"],
    denyPatterns: patterns,
    hasOpencodeGoKey: false,
    hasOpencodeGo2Key: false,
    hasOpenrouterKey: true,
    hasOpenaiAuth: false,
    requested: "",
    fallbackModel: "opencode/big-pickle",
  };
  const failed = finalizeOpencodeModel({
    ...common,
    discoveredModel: "openrouter/foo:free",
    discoveryStatus: 1,
    discoveryTeeStatus: 0,
  });
  assert.equal(failed.ok, true);
  if (failed.ok) assert.equal(failed.value.model, "opencode/big-pickle");

  const unusable = finalizeOpencodeModel({
    ...common,
    discoveredModel: "openai/gpt-6-luna",
    discoveryStatus: 0,
    discoveryTeeStatus: 0,
  });
  assert.equal(unusable.ok, true);
  if (unusable.ok) assert.equal(unusable.value.model, "opencode/big-pickle");
});
