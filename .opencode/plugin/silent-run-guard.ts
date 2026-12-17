import { type AnyEvent } from "../classify.ts";
import { writeFileSync } from "node:fs";

// .ts extension REQUIRED for Node type stripping

function createLifecycle() {
  let lastActivity = Date.now();
  let lastSessionID = "unknown";
  let limitMs = 0;
  let timer: ReturnType<typeof setInterval> | undefined;
  let cleanedUp = false;

  const cleanup = (): void => {
    if (cleanedUp) return;
    cleanedUp = true;
    if (timer) {
      clearInterval(timer);
      timer = undefined;
    }
  };

  // shortcut: total event silence also covers a long `task` subagent call that emits no events, add a session.idle exemption when silent subagent runs may exceed the timeout.
  const check = (): void => {
    if (cleanedUp) return;
    if (Date.now() - lastActivity < limitMs) return;
    cleanup();
    const model = process.env.MODEL ?? "unknown";
    const marker = {
      reason: "zero_progress",
      model,
      provider: model.includes("/") ? model.split("/")[0] : "unknown",
      sessionID: lastSessionID,
      message: `no opencode event for ${limitMs}ms (limit ${limitMs / 60_000}m)`,
      stage: process.env.OPENCODE_FATAL_STAGE ?? "unknown",
      at: new Date().toISOString(),
    };
    const path = `${process.env.RUNNER_TEMP ?? "/tmp"}/opencode-fatal.json`;
    try {
      writeFileSync(path, JSON.stringify(marker));
    } finally {
      process.exit(1);
    }
  };

  const arm = (): void => {
    if (timer || cleanedUp) return;
    const value = process.env.NO_OUTPUT_TIMEOUT_MINUTES;
    const minutes = Number(value);
    if (!value || !Number.isFinite(minutes) || minutes <= 0) return;
    limitMs = minutes * 60_000;
    lastActivity = Date.now();
    timer = setInterval(check, 5000);
    timer.unref();
  };

  const track = (event: AnyEvent): void => {
    if (cleanedUp) return;
    lastActivity = Date.now();
    const e = event as any;
    const props = e.properties ?? e.data;
    const sessionID = props?.sessionID ?? e.sessionID;
    if (sessionID) lastSessionID = sessionID;
  };

  return { arm, cleanup, track };
}

async function startPullLoop(
  subscribe: (options: { signal: AbortSignal }) => unknown,
  shape: "v1" | "v2",
): Promise<() => void> {
  const controller = new AbortController();
  const lifecycle = createLifecycle();
  let result: unknown;
  try {
    result = await subscribe({ signal: controller.signal });
  } catch (error) {
    console.error(
      `silent-run-guard: subscribing to the ${shape} event stream failed: ${String(error)}`,
    );
    throw error;
  }
  const stream = (result as any)?.stream ?? result;
  if (!stream || typeof stream[Symbol.asyncIterator] !== "function") {
    const detail = stream === undefined ? "undefined" : typeof stream;
    console.error(
      `silent-run-guard: ${shape} event stream is not async-iterable (got ${detail}); zero-progress handling is NOT installed`,
    );
    throw new Error(
      `silent-run-guard: ${shape} event stream is not async-iterable (got ${detail})`,
    );
  }
  lifecycle.arm();
  void (async () => {
    try {
      for await (const event of stream) lifecycle.track(event);
    } catch (error) {
      console.error("silent-run-guard: event stream failed:", String(error));
    } finally {
      lifecycle.cleanup();
    }
  })();
  return () => {
    lifecycle.cleanup();
    controller.abort();
  };
}

function describeSetupContext(context: unknown): string {
  if (!context || typeof context !== "object")
    return `context is ${String(context)}`;
  return `context keys [${Object.keys(context).join(", ")}], context.event.subscribe=${typeof (context as any).event?.subscribe}, context.client.event.subscribe=${typeof (context as any).client?.event?.subscribe}`;
}

let activeServerLifecycle: ReturnType<typeof createLifecycle> | undefined;

const plugin = {
  id: "silent-run-guard",
  async server(_input: unknown) {
    if (activeServerLifecycle) {
      activeServerLifecycle.cleanup();
      activeServerLifecycle = undefined;
    }
    const lifecycle = createLifecycle();
    activeServerLifecycle = lifecycle;
    lifecycle.arm();
    return {
      event: async ({ event }: { event: AnyEvent }) => {
        lifecycle.track(event);
      },
    };
  },
  async setup(context: any) {
    if (typeof context?.event?.subscribe === "function") {
      return startPullLoop((options) => context.event.subscribe(options), "v2");
    }
    if (typeof context?.client?.event?.subscribe === "function") {
      return startPullLoop(
        (options) => context.client.event.subscribe(options),
        "v1",
      );
    }
    console.error(
      `silent-run-guard: no usable event stream in setup context (${describeSetupContext(context)}); expected context.event.subscribe (v2) or context.client.event.subscribe (v1)`,
    );
    throw new Error(
      "silent-run-guard: no usable event stream in setup context",
    );
  },
};

export default plugin;
