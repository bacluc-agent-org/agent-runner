import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

const ENV_KEYS = [
  "MODEL",
  "RUNNER_TEMP",
  "OPENCODE_FATAL_STAGE",
  "NO_OUTPUT_TIMEOUT_MINUTES",
];

const withTempDir = (name) => {
  const dir = mkdtempSync(join(tmpdir(), `silent-run-guard-${name}-`));
  return { dir, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
};

const setEnv = (values) => {
  const saved = {};
  for (const key of ENV_KEYS) {
    saved[key] = process.env[key];
    delete process.env[key];
  }
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined) process.env[key] = value;
  }
  return () => {
    for (const key of ENV_KEYS) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
  };
};

const mockExit = () => {
  const original = process.exit;
  let code = null;
  process.exit = (value) => {
    code = value;
    throw new Error("exit");
  };
  return {
    get code() {
      return code;
    },
    restore() {
      process.exit = original;
    },
  };
};

const mockNow = (start) => {
  const original = Date.now;
  let current = start;
  Date.now = () => current;
  return {
    advance(ms) {
      current += ms;
    },
    restore() {
      Date.now = original;
    },
  };
};

const mockInterval = () => {
  const original = globalThis.setInterval;
  const originalClear = globalThis.clearInterval;
  const delays = [];
  const callbacks = [];
  const cleared = [];
  const handles = [];
  let callback = null;
  let unrefs = 0;
  globalThis.setInterval = (fn, delay) => {
    delays.push(delay);
    callbacks.push(fn);
    callback = fn;
    const handle = {
      unref() {
        unrefs += 1;
      },
    };
    handles.push(handle);
    return handle;
  };
  globalThis.clearInterval = (handle) => {
    cleared.push(handle);
  };
  return {
    delays,
    callbacks,
    cleared,
    handles,
    get callback() {
      return callback;
    },
    get unrefs() {
      return unrefs;
    },
    restore() {
      globalThis.setInterval = original;
      globalThis.clearInterval = originalClear;
    },
  };
};

let importCount = 0;
const loadPlugin = async (name) => {
  const module = await import(
    `./silent-run-guard.ts?case=${name}-${importCount++}`
  );
  return module.default;
};

const markerPath = (dir) => join(dir, "opencode-fatal.json");

test("does not arm when NO_OUTPUT_TIMEOUT_MINUTES is unset", async () => {
  const env = setEnv({ MODEL: "opencode/big-pickle", RUNNER_TEMP: "/tmp" });
  const clock = mockNow(1_000);
  const interval = mockInterval();
  try {
    const plugin = await loadPlugin("unset");
    await plugin.server({});
    assert.deepEqual(interval.delays, []);
  } finally {
    interval.restore();
    clock.restore();
    env();
  }
});

test("steady events past the window never expire", async () => {
  const { dir, cleanup } = withTempDir("steady");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    RUNNER_TEMP: dir,
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const clock = mockNow(0);
  const interval = mockInterval();
  const exit = mockExit();
  try {
    const plugin = await loadPlugin("steady");
    const hooks = await plugin.server({});
    assert.deepEqual(interval.delays, [5000]);
    assert.equal(interval.unrefs, 1);
    for (let i = 0; i < 4; i += 1) {
      clock.advance(30_000);
      await hooks.event({
        event: {
          type: "message.part.updated",
          properties: { sessionID: "s1" },
        },
      });
      interval.callback();
    }
    assert.equal(exit.code, null);
    assert.equal(existsSync(markerPath(dir)), false);
  } finally {
    exit.restore();
    interval.restore();
    clock.restore();
    env();
    cleanup();
  }
});

test("silence past the window writes zero_progress and exits 1", async () => {
  const { dir, cleanup } = withTempDir("silence");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    RUNNER_TEMP: dir,
    OPENCODE_FATAL_STAGE: "coordinator",
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const clock = mockNow(10_000);
  const interval = mockInterval();
  const exit = mockExit();
  try {
    const plugin = await loadPlugin("silence");
    const hooks = await plugin.server({});
    await hooks.event({
      event: { type: "message.part.updated", properties: { sessionID: "s1" } },
    });
    clock.advance(60_000);
    assert.throws(() => interval.callback(), /exit/);
    assert.equal(exit.code, 1);
    const marker = JSON.parse(readFileSync(markerPath(dir), "utf8"));
    assert.equal(marker.reason, "zero_progress");
    assert.equal(marker.model, "opencode/big-pickle");
    assert.equal(marker.provider, "opencode");
    assert.equal(marker.sessionID, "s1");
    assert.match(
      marker.message,
      /^no opencode event for 60000ms \(limit 1m\)$/,
    );
    assert.equal(marker.stage, "coordinator");
    assert.ok(marker.at);
  } finally {
    exit.restore();
    interval.restore();
    clock.restore();
    env();
    cleanup();
  }
});

test("invalid, zero and negative timeouts disable the guard", async () => {
  for (const value of ["abc", "0", "-5"]) {
    const env = setEnv({
      MODEL: "opencode/big-pickle",
      RUNNER_TEMP: "/tmp",
      NO_OUTPUT_TIMEOUT_MINUTES: value,
    });
    const clock = mockNow(0);
    const interval = mockInterval();
    try {
      const plugin = await loadPlugin(`disabled-${value}`);
      await plugin.server({});
      assert.deepEqual(interval.delays, [], `value ${value}`);
    } finally {
      interval.restore();
      clock.restore();
      env();
    }
  }
});

const v1Context = (events) => ({
  client: {
    event: {
      subscribe: async () => ({
        stream: (async function* () {
          for (const event of events) yield event;
        })(),
      }),
    },
  },
});

const v2Context = (events) => ({
  event: {
    subscribe: async () =>
      (async function* () {
        for (const event of events) yield event;
      })(),
  },
});

for (const [shape, makeContext] of [
  ["v1", v1Context],
  ["v2", v2Context],
]) {
  test(`setup ${shape} arms and does not write a marker`, async () => {
    const { dir, cleanup } = withTempDir(`setup-${shape}`);
    const env = setEnv({
      MODEL: "opencode/big-pickle",
      RUNNER_TEMP: dir,
      NO_OUTPUT_TIMEOUT_MINUTES: "1",
    });
    const clock = mockNow(0);
    const interval = mockInterval();
    const exit = mockExit();
    try {
      const plugin = await loadPlugin(`setup-${shape}`);
      const unsubscribe = await plugin.setup(
        makeContext([
          {
            type: "message.part.updated",
            properties: { sessionID: "s1" },
          },
        ]),
      );
      await new Promise((resolve) => setTimeout(resolve, 10));
      assert.deepEqual(interval.delays, [5000]);
      interval.callback();
      assert.equal(exit.code, null);
      assert.equal(existsSync(markerPath(dir)), false);
      unsubscribe();
    } finally {
      exit.restore();
      interval.restore();
      clock.restore();
      env();
      cleanup();
    }
  });
}

test("keeps timer and activity state separate for concurrent lifecycles", async () => {
  const first = withTempDir("concurrent-first");
  const second = withTempDir("concurrent-second");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const clock = mockNow(0);
  const interval = mockInterval();
  const exit = mockExit();
  try {
    const plugin = await loadPlugin("concurrent");
    const never = () =>
      (async function* () {
        await new Promise(() => {});
      })();
    const firstUnsubscribe = await plugin.setup({
      event: { subscribe: async () => never() },
    });
    const secondUnsubscribe = await plugin.setup({
      event: { subscribe: async () => never() },
    });
    assert.equal(interval.delays.length, 2);
    firstUnsubscribe();
    secondUnsubscribe();
  } finally {
    exit.restore();
    interval.restore();
    clock.restore();
    env();
    first.cleanup();
    second.cleanup();
  }
});

test("cleans up once when a lifecycle is unsubscribed and its stream terminates", async () => {
  const { dir, cleanup } = withTempDir("cleanup");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    RUNNER_TEMP: dir,
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const interval = mockInterval();
  try {
    const plugin = await loadPlugin("cleanup");
    let resolveStream;
    const stream = new Promise((resolve) => {
      resolveStream = resolve;
    });
    const unsubscribe = await plugin.setup({
      event: {
        subscribe: async () => ({
          stream: (async function* () {
            await stream;
          })(),
        }),
      },
    });
    unsubscribe();
    unsubscribe();
    resolveStream();
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(interval.cleared.length, 1);
  } finally {
    interval.restore();
    env();
    cleanup();
  }
});

test("keeps activity and session state separate for server lifecycles", async () => {
  const { dir, cleanup } = withTempDir("server-lifecycles");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    RUNNER_TEMP: dir,
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const clock = mockNow(0);
  const interval = mockInterval();
  const exit = mockExit();
  try {
    const plugin = await loadPlugin("server-lifecycles");
    const first = await plugin.server({});
    await first.event({
      event: { type: "message.part.updated", properties: { sessionID: "s1" } },
    });
    const second = await plugin.server({});
    await second.event({
      event: { type: "message.part.updated", properties: { sessionID: "s2" } },
    });
    assert.equal(interval.callbacks.length, 2);
    assert.equal(interval.cleared.length, 1);
    assert.equal(interval.cleared[0], interval.handles[0]);
    clock.advance(60_000);
    assert.doesNotThrow(() => interval.callbacks[0]());
    assert.equal(exit.code, null);
    assert.equal(existsSync(markerPath(dir)), false);
    assert.throws(() => interval.callbacks[1](), /exit/);
    assert.equal(exit.code, 1);
    const marker = JSON.parse(readFileSync(markerPath(dir), "utf8"));
    assert.equal(marker.sessionID, "s2");
  } finally {
    exit.restore();
    interval.restore();
    clock.restore();
    env();
    cleanup();
  }
});

test("disposes the previous server lifecycle when a newer one is created", async () => {
  const { dir, cleanup } = withTempDir("server-lifecycle-dispose");
  const env = setEnv({
    MODEL: "opencode/big-pickle",
    RUNNER_TEMP: dir,
    NO_OUTPUT_TIMEOUT_MINUTES: "1",
  });
  const clock = mockNow(0);
  const interval = mockInterval();
  const exit = mockExit();
  try {
    const plugin = await loadPlugin("server-lifecycle-dispose");
    const first = await plugin.server({});
    await first.event({
      event: { type: "message.part.updated", properties: { sessionID: "s1" } },
    });
    const second = await plugin.server({});
    assert.equal(interval.cleared.length, 1);
    assert.equal(interval.cleared[0], interval.handles[0]);
    await second.event({
      event: { type: "message.part.updated", properties: { sessionID: "s2" } },
    });
    clock.advance(60_000);
    assert.doesNotThrow(() => interval.callbacks[0]());
    assert.equal(exit.code, null);
    assert.equal(existsSync(markerPath(dir)), false);
    assert.throws(() => interval.callbacks[1](), /exit/);
    assert.equal(exit.code, 1);
    const marker = JSON.parse(readFileSync(markerPath(dir), "utf8"));
    assert.equal(marker.sessionID, "s2");
  } finally {
    exit.restore();
    interval.restore();
    clock.restore();
    env();
    cleanup();
  }
});
