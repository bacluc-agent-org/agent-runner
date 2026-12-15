import {
  finalizeOpencodeModel,
  parseDenyPatterns,
  selectModel,
  selectOpencodeModel,
  type SelectionMode,
} from "../workflows/select-model.ts";
import { readFileSync } from "node:fs";
import { parseArgs } from "node:util";

type Mode = "hourly" | "refine" | "opencode-select" | "opencode-finalize";

function usage(): string {
  return [
    "Usage: node --experimental-strip-types src/cli/select-model.ts --mode <hourly|refine|opencode-select|opencode-finalize> --deny-list <path> [options]",
    "Options:",
    "  --available-models-file <path>   Newline-delimited available models",
    "  --available-models <text>        Newline-delimited available models",
    "  --requested <model>              Requested model (opencode modes)",
    "  --has-opencode-go-key <0|1>",
    "  --has-opencode-go-2-key <0|1>",
    "  --has-openrouter-key <0|1>",
    "  --has-openai-auth <0|1>",
    "  --fallback-model <model>         Fallback model (opencode-finalize)",
    "  --discovered-model <model>       Discovered model (opencode-finalize)",
    "  --discovery-status <n>           Discovery exit status (opencode-finalize)",
    "  --discovery-tee-status <n>       Discovery tee exit status (opencode-finalize)",
  ].join("\n");
}

function fail(message: string, code = 2): never {
  console.error(message);
  process.exit(code);
}

function parseBool(value: string | undefined, name: string): boolean {
  if (value === undefined || value === "" || value === "0" || value === "false")
    return false;
  if (value === "1" || value === "true") return true;
  fail(`Invalid boolean for ${name}: ${value}`);
}

function parseIntArg(value: string | undefined, name: string): number {
  if (value === undefined || value === "") return 0;
  if (!/^-?\d+$/.test(value)) fail(`Invalid integer for ${name}: ${value}`);
  return Number(value);
}

function readModels(
  modelsFile: string | undefined,
  modelsText: string | undefined,
): string[] {
  let text = "";
  if (modelsFile !== undefined) {
    text = readFileSync(modelsFile, "utf8");
  } else if (modelsText !== undefined) {
    text = modelsText;
  } else {
    fail("Missing --available-models-file or --available-models");
  }
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

function emit(lines: Record<string, string | boolean | number>): void {
  for (const [key, value] of Object.entries(lines)) {
    console.log(`${key}=${String(value)}`);
  }
}

function main(): void {
  const parsed = parseArgs({
    args: process.argv.slice(2),
    options: {
      mode: { type: "string" },
      "deny-list": { type: "string" },
      "available-models-file": { type: "string" },
      "available-models": { type: "string" },
      requested: { type: "string" },
      "has-opencode-go-key": { type: "string" },
      "has-opencode-go-2-key": { type: "string" },
      "has-openrouter-key": { type: "string" },
      "has-openai-auth": { type: "string" },
      "fallback-model": { type: "string" },
      "discovered-model": { type: "string" },
      "discovery-status": { type: "string" },
      "discovery-tee-status": { type: "string" },
      "discovery-timed-out": { type: "string" },
    },
    strict: true,
  });

  const mode = parsed.values.mode as Mode | undefined;
  if (
    !mode ||
    !["hourly", "refine", "opencode-select", "opencode-finalize"].includes(mode)
  ) {
    fail(usage());
  }
  const denyListPath = parsed.values["deny-list"];
  if (!denyListPath) fail(usage());

  let denyPatterns;
  try {
    denyPatterns = parseDenyPatterns(readFileSync(denyListPath, "utf8"));
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    console.error(message);
    process.exit(2);
  }

  const availableModels = readModels(
    parsed.values["available-models-file"],
    parsed.values["available-models"],
  );
  const common = {
    availableModels,
    denyPatterns,
    hasOpencodeGoKey: parseBool(
      parsed.values["has-opencode-go-key"],
      "--has-opencode-go-key",
    ),
    hasOpencodeGo2Key: parseBool(
      parsed.values["has-opencode-go-2-key"],
      "--has-opencode-go-2-key",
    ),
    hasOpenrouterKey: parseBool(
      parsed.values["has-openrouter-key"],
      "--has-openrouter-key",
    ),
    hasOpenaiAuth: parseBool(
      parsed.values["has-openai-auth"],
      "--has-openai-auth",
    ),
  };

  if (mode === "hourly" || mode === "refine") {
    const result = selectModel({ ...common, mode: mode as SelectionMode });
    if (!result) {
      const label = mode === "hourly" ? "issue-selection" : "refinement";
      console.error(`No ${label} model is available; not dispatching.`);
      process.exit(1);
    }
    emit({ model: result.model, model_source: result.source });
    return;
  }

  if (mode === "opencode-select") {
    const result = selectOpencodeModel({
      ...common,
      requested: parsed.values.requested ?? "",
    });
    if (!result.ok) {
      if (result.error.includes("openai/* but no valid auth.json")) {
        console.error(`::error::${result.error}`);
      } else {
        console.error(result.error);
      }
      process.exit(result.exitCode);
    }
    emit({
      model: result.value.model,
      model_source: result.value.source,
      fallback_model: result.value.fallbackModel,
      needs_discovery: result.value.needsDiscovery ? "1" : "0",
      requested: result.value.requested,
      resolution: result.value.resolution,
    });
    return;
  }

  const result = finalizeOpencodeModel({
    ...common,
    requested: parsed.values.requested ?? "",
    fallbackModel: parsed.values["fallback-model"] ?? "",
    discoveredModel: parsed.values["discovered-model"] ?? "",
    discoveryStatus: parseIntArg(
      parsed.values["discovery-status"],
      "--discovery-status",
    ),
    discoveryTeeStatus: parseIntArg(
      parsed.values["discovery-tee-status"],
      "--discovery-tee-status",
    ),
  });
  if (!result.ok) {
    console.error(result.error);
    process.exit(result.exitCode);
  }
  emit({
    model: result.value.model,
    model_source: result.value.source,
    fallback_model: result.value.fallbackModel,
    needs_discovery: "0",
    requested: result.value.requested,
    resolution: result.value.resolution,
  });
}

main();
