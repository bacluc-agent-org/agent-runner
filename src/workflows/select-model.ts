export type SelectionMode = "hourly" | "refine" | "opencode";

export type SelectionInputs = {
  mode: SelectionMode;
  availableModels: string[];
  denyPatterns: RegExp[];
  hasOpencodeGoKey: boolean;
  hasOpencodeGo2Key: boolean;
  hasOpenrouterKey: boolean;
  hasOpenaiAuth: boolean;
};

export type SelectionResult = {
  model: string;
  source: string;
};

export type ResolveResult =
  | { status: "available"; model: string }
  | { status: "ambiguous"; matches: string[] }
  | { status: "unavailable" };

const OPENAI_ALIAS: Record<string, string> = {
  "qwen-3.8-flash": "opencode-go-openai/qwen3.8-flash",
};

export function parseDenyPatterns(text: string): RegExp[] {
  const lines = text.split(/\r?\n/);
  if (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  if (lines.length === 0) {
    throw new Error("deny list is empty");
  }
  return lines.map((line, index) => {
    if (line.trim() === "") {
      throw new Error(`deny list line ${index + 1} is blank`);
    }
    try {
      return new RegExp(line);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(`deny list line ${index + 1} is invalid: ${message}`);
    }
  });
}

export function isDenied(model: string, patterns: RegExp[]): boolean {
  return patterns.some((pattern) => pattern.test(model));
}

export function filterDenied(models: string[], patterns: RegExp[]): string[] {
  return models.filter((model) => !isDenied(model, patterns));
}

function dedupe(models: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const model of models) {
    if (seen.has(model)) continue;
    seen.add(model);
    out.push(model);
  }
  return out;
}

function isFreeModel(model: string): boolean {
  return /^(opencode|openrouter)\/[^ \t]+(-free|:free)$/.test(model);
}

function isOpenaiModel(model: string): boolean {
  return /^openai\//.test(model);
}

function availableSet(models: string[]): Set<string> {
  return new Set(models);
}

export function preferredCandidates(
  mode: SelectionMode,
  availableModels: string[],
  denyPatterns: RegExp[],
): string[] {
  const allowed = filterDenied(availableModels, denyPatterns);
  const free = dedupe(allowed.filter(isFreeModel));
  const openai = dedupe(allowed.filter(isOpenaiModel));

  if (mode === "hourly") {
    return [
      "opencode-go-openai/qwen3.8-flash",
      "opencode-go-openai-2/qwen3.8-flash",
      "opencode/big-pickle",
      ...free,
    ];
  }

  if (mode === "refine") {
    return [
      "opencode-go-openai/qwen3.8-flash",
      "opencode-go-openai-2/qwen3.8-flash",
      "opencode/big-pickle",
      ...openai,
      ...free,
    ];
  }

  return [
    "opencode/big-pickle",
    "opencode-go-openai/qwen3.8-flash",
    "opencode-go-openai-2/qwen3.8-flash",
    ...openai,
    ...free,
  ];
}

export function canUseModel(
  model: string,
  inputs: Omit<SelectionInputs, "denyPatterns" | "availableModels" | "mode"> & {
    available: Set<string>;
    mode: SelectionMode;
  },
): boolean {
  switch (model) {
    case "opencode-go-openai/qwen3.8-flash":
      return inputs.available.has(model) && inputs.hasOpencodeGoKey;
    case "opencode-go-openai-2/qwen3.8-flash":
      return inputs.available.has(model) && inputs.hasOpencodeGo2Key;
    case "opencode/big-pickle":
      return inputs.available.has(model);
    default:
      if (/^opencode\/.*-free$/.test(model)) return inputs.available.has(model);
      if (/^openrouter\/.*:free$/.test(model))
        return inputs.available.has(model) && inputs.hasOpenrouterKey;
      if (/^openai\//.test(model)) {
        if (inputs.mode !== "opencode") return false;
        return inputs.available.has(model) && inputs.hasOpenaiAuth;
      }
      return false;
  }
}

export function selectModel(inputs: SelectionInputs): SelectionResult | null {
  const available = availableSet(inputs.availableModels);
  const candidates = preferredCandidates(
    inputs.mode,
    inputs.availableModels,
    inputs.denyPatterns,
  );
  for (const candidate of candidates) {
    if (canUseModel(candidate, { ...inputs, available })) {
      return { model: candidate, source: "preferred list" };
    }
  }

  const fallback = filterDenied(inputs.availableModels, inputs.denyPatterns)[0];
  if (!fallback) return null;
  return { model: fallback, source: "last resort (deny-list filtered)" };
}

function normalizeModelName(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]/g, "");
}

export function resolveRequestedModel(
  requested: string,
  availableModels: string[],
): ResolveResult {
  if (availableModels.includes(requested)) {
    return { status: "available", model: requested };
  }

  if (!requested.includes("/")) {
    const alias = OPENAI_ALIAS[requested];
    if (alias !== undefined) {
      const matches = availableModels.filter((model) => model === alias);
      if (matches.length === 1)
        return { status: "available", model: matches[0] };
      if (matches.length > 1) return { status: "ambiguous", matches };
    }

    const normalized = normalizeModelName(requested);
    const matches = availableModels.filter((model) => {
      const tail = model.split("/").at(-1) ?? model;
      return normalizeModelName(tail) === normalized;
    });
    if (matches.length === 1) return { status: "available", model: matches[0] };
    if (matches.length > 1) return { status: "ambiguous", matches };
  }

  return { status: "unavailable" };
}

export type OpencodeSelectResult = {
  model: string;
  source: string;
  fallbackModel: string;
  needsDiscovery: boolean;
  requested: string;
  resolution: string;
};

export function selectOpencodeModel(
  inputs: Omit<SelectionInputs, "mode"> & { requested: string },
):
  | { ok: true; value: OpencodeSelectResult }
  | { ok: false; error: string; exitCode: number } {
  const fallback = selectModel({ ...inputs, mode: "opencode" });
  const fallbackModel = fallback?.model ?? "";
  const requested = inputs.requested.trim();

  if (!requested) {
    if (!fallbackModel) {
      return {
        ok: false,
        error: "No coordinator fallback model is available; not dispatching.",
        exitCode: 1,
      };
    }
    return {
      ok: true,
      value: {
        model: fallbackModel,
        source:
          fallback?.source ?? "fallback: last resort (deny-list filtered)",
        fallbackModel,
        needsDiscovery: true,
        requested: "",
        resolution: "none",
      },
    };
  }

  if (isDenied(requested, inputs.denyPatterns)) {
    if (fallbackModel) {
      return {
        ok: true,
        value: {
          model: fallbackModel,
          source: "fallback: deny-listed requested model",
          fallbackModel,
          needsDiscovery: false,
          requested,
          resolution: "deny-listed",
        },
      };
    }
    return {
      ok: false,
      error: `Model availability: requested ${JSON.stringify(requested)} is deny-listed and no fallback is available; refusing to dispatch.`,
      exitCode: 1,
    };
  }

  if (requested.startsWith("openai/")) {
    if (inputs.hasOpenaiAuth) {
      return {
        ok: true,
        value: {
          model: requested,
          source: "requested",
          fallbackModel,
          needsDiscovery: false,
          requested,
          resolution: "openai-auth",
        },
      };
    }
    return {
      ok: false,
      error: `Model availability: requested ${JSON.stringify(requested)} is openai/* but no valid auth.json is present (OPENCODE_AUTH_CONTENT empty or invalid); cannot run openai models.`,
      exitCode: 1,
    };
  }

  const resolved = resolveRequestedModel(requested, inputs.availableModels);
  if (resolved.status === "available") {
    let model = resolved.model;
    let source = "requested";
    let resolution = "available";
    if (!inputs.requested.trim()) {
      // unreachable, but keep type-safe
    }
    if (isDenied(model, inputs.denyPatterns)) {
      if (!fallbackModel) {
        return {
          ok: false,
          error: `Model availability: requested ${JSON.stringify(requested)} resolved to deny-listed model ${JSON.stringify(model)} and no fallback is available; not dispatching.`,
          exitCode: 1,
        };
      }
      return {
        ok: true,
        value: {
          model: fallbackModel,
          source: "fallback: deny-listed requested model",
          fallbackModel,
          needsDiscovery: false,
          requested,
          resolution: "resolved-deny-listed",
        },
      };
    }
    return {
      ok: true,
      value: {
        model,
        source,
        fallbackModel,
        needsDiscovery: false,
        requested,
        resolution,
      },
    };
  }

  if (!fallbackModel) {
    const detail =
      resolved.status === "ambiguous"
        ? `ambiguous (${resolved.matches.join(",")})`
        : "unavailable";
    return {
      ok: false,
      error: `Model availability: requested ${JSON.stringify(requested)} is unavailable (${detail}); cannot run coordinator.`,
      exitCode: 1,
    };
  }

  const fallbackResolved = resolveRequestedModel(
    fallbackModel,
    inputs.availableModels,
  );
  if (fallbackResolved.status !== "available") {
    const detail =
      fallbackResolved.status === "ambiguous"
        ? `ambiguous (${fallbackResolved.matches.join(",")})`
        : "unavailable";
    return {
      ok: false,
      error: `Model availability: fallback requested ${JSON.stringify(fallbackModel)} is unavailable (${detail}); cannot run coordinator.`,
      exitCode: 1,
    };
  }

  return {
    ok: true,
    value: {
      model: fallbackResolved.model,
      source: fallback?.source ?? "fallback: last resort (deny-list filtered)",
      fallbackModel,
      needsDiscovery: false,
      requested,
      resolution:
        resolved.status === "ambiguous"
          ? `ambiguous:${resolved.matches.join(",")}`
          : "unavailable",
    },
  };
}

export function finalizeOpencodeModel(
  inputs: Omit<SelectionInputs, "mode"> & {
    requested: string;
    fallbackModel: string;
    discoveredModel: string;
    discoveryStatus: number;
    discoveryTeeStatus: number;
  },
):
  | { ok: true; value: OpencodeSelectResult }
  | { ok: false; error: string; exitCode: number } {
  const requested = inputs.requested.trim();
  if (requested) {
    return selectOpencodeModel({ ...inputs, requested });
  }

  const fallbackModel = inputs.fallbackModel.trim();
  if (!fallbackModel) {
    return {
      ok: false,
      error: "No coordinator fallback model is available; not dispatching.",
      exitCode: 1,
    };
  }

  let model = inputs.discoveredModel.trim();
  let source = "discovery";
  let resolution = "discovery";

  if (inputs.discoveryStatus !== 0 || inputs.discoveryTeeStatus !== 0) {
    model = fallbackModel;
    source = "fallback: preferred list";
    resolution =
      inputs.discoveryStatus !== 0
        ? "discovery-failed"
        : "discovery-tee-failed";
  } else if (
    !model ||
    !inputs.availableModels.includes(model) ||
    isDenied(model, inputs.denyPatterns)
  ) {
    model = fallbackModel;
    source = "fallback: preferred list";
    resolution = "discovery-unusable";
  }

  if (isDenied(model, inputs.denyPatterns)) {
    // fallback itself deny-listed would be odd, but be safe
    const fallback = selectModel({ ...inputs, mode: "opencode" });
    if (!fallback) {
      return {
        ok: false,
        error: `Model availability: selected ${JSON.stringify(model)} is deny-listed and no fallback is available; not dispatching.`,
        exitCode: 1,
      };
    }
    model = fallback.model;
    source = "fallback: deny-listed requested model";
    resolution = "resolved-deny-listed";
  }

  const resolved = resolveRequestedModel(model, inputs.availableModels);
  if (resolved.status === "available") {
    model = resolved.model;
  }

  return {
    ok: true,
    value: {
      model,
      source,
      fallbackModel,
      needsDiscovery: false,
      requested: "",
      resolution,
    },
  };
}
