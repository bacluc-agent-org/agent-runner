import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { Readable } from "node:stream";

const upstream = process.env.OPENAI_OAUTH_UPSTREAM ?? "https://chatgpt.com";
const tokenUrl =
  process.env.OPENAI_OAUTH_TOKEN_URL ?? "https://auth.openai.com/oauth/token";
const clientId =
  process.env.OPENAI_OAUTH_CLIENT_ID || "app_EMoamEEZ73f0CkXaXp7hrann";
const version = process.env.OPENCODE_VERSION || "2.2.5";
const callerKey =
  process.env.OPENAI_PROXY_CALLER_KEY ??
  process.env.OPENAI_OAUTH_CALLER_KEY ??
  "";
const skewOverride = Number(process.env.OPENAI_OAUTH_REFRESH_SKEW_MS);
// Empty/invalid env must not collapse the skew to 0; randomize 5-10 min otherwise.
const refreshSkew =
  Number.isFinite(skewOverride) && skewOverride > 0
    ? skewOverride
    : 300000 + Math.floor(Math.random() * 300001);
const PERSIST_TIMEOUT_MS = 30000;
const accessToken = { value: process.env.OPENAI_ACCESS_TOKEN ?? "" };
const refreshToken = { value: process.env.OPENAI_REFRESH_TOKEN ?? "" };
let refreshFlight: Promise<void> | undefined;
let persistFlight: Promise<void> | undefined;
let expiresAt = Number(process.env.OPENAI_ACCESS_TOKEN_EXPIRES_AT ?? 0);

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function persistSecretOnce(name: string, value: string): Promise<void> {
  const ghToken =
    process.env.BACLUC_AGENT_GITHUB_TOKEN || process.env.GITHUB_TOKEN;
  const child = spawn(
    "gh",
    ["secret", "set", name, "--repo", process.env.GITHUB_REPOSITORY!],
    {
      stdio: ["pipe", "ignore", "ignore"],
      env: { ...process.env, ...(ghToken ? { GH_TOKEN: ghToken } : {}) },
    },
  );
  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (error?: Error): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (error) reject(error);
      else resolve();
    };
    const timer = setTimeout(() => {
      child.kill();
      settle(
        new Error(
          `refresh token persistence timed out after ${PERSIST_TIMEOUT_MS}ms`,
        ),
      );
    }, PERSIST_TIMEOUT_MS);
    child.once("error", settle);
    child.once("exit", (code) =>
      settle(
        code === 0
          ? undefined
          : new Error(
              `refresh token persistence failed with exit code ${code}`,
            ),
      ),
    );
    child.stdin.once("error", settle);
    try {
      child.stdin.end(value);
    } catch (error) {
      settle(error instanceof Error ? error : new Error(String(error)));
    }
  });
}

async function persistSecret(name: string, value: string): Promise<void> {
  if (
    process.env.OPENAI_REFRESH_TOKEN_PERSIST !== "1" ||
    !process.env.GITHUB_REPOSITORY
  )
    return;
  const delays = [1000, 2000];
  let lastError: unknown;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await persistSecretOnce(name, value);
      return;
    } catch (error) {
      lastError = error;
      if (attempt < delays.length) await sleep(delays[attempt]);
      else
        console.error(
          `${name} persistence failed: ${error instanceof Error ? error.message : String(error)}`,
        );
    }
  }
  throw new Error(
    `${name} persistence failed: ${lastError instanceof Error ? lastError.message : String(lastError)}`,
  );
}

function accountId(value: string): string {
  try {
    const payload = JSON.parse(
      Buffer.from(value.split(".")[1], "base64url").toString(),
    );
    const id = payload["https://api.openai.com/auth"]?.chatgpt_account_id;
    if (typeof id !== "string" || !id) throw new Error();
    return id;
  } catch {
    throw new Error("OAuth token has no ChatGPT account id");
  }
}

function tokenExpiry(value: string): number {
  if (expiresAt > 0) return expiresAt;
  try {
    const exp = JSON.parse(
      Buffer.from(value.split(".")[1], "base64url").toString(),
    ).exp;
    return typeof exp === "number" ? exp * 1000 : Number.POSITIVE_INFINITY;
  } catch {
    return Number.POSITIVE_INFINITY;
  }
}

async function refresh(): Promise<void> {
  if (!refreshToken.value)
    throw new Error("OAuth credential has no refresh token");
  const response = await fetch(tokenUrl, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      "User-Agent": `opencode/${version}`,
    },
    body: new URLSearchParams({
      grant_type: "refresh_token",
      refresh_token: refreshToken.value,
      client_id: clientId,
      scope: "openid profile email offline_access",
    }),
  });
  if (!response.ok)
    throw new Error(`OAuth refresh failed with HTTP ${response.status}`);
  const result = (await response.json()) as {
    access_token?: string;
    refresh_token?: string;
    expires_in?: number;
  };
  if (!result.access_token)
    throw new Error("OAuth refresh returned no access token");
  if (result.refresh_token) {
    const persist = (persistFlight ?? Promise.resolve()).then(() =>
      persistSecret("CHATGPT_REFRESH_TOKEN", result.refresh_token!),
    );
    persistFlight = persist.catch(() => {});
    await persist;
    refreshToken.value = result.refresh_token;
  }
  const persistAccess = (persistFlight ?? Promise.resolve()).then(() =>
    persistSecret("CHATGPT_ACCESS_TOKEN", result.access_token),
  );
  persistFlight = persistAccess.catch(() => {});
  accessToken.value = result.access_token;
  const expiresIn = Number(result.expires_in);
  expiresAt =
    Date.now() +
    (Number.isFinite(expiresIn) && expiresIn > 0 ? expiresIn : 3600) * 1000;
}

async function validAccessToken(): Promise<string> {
  if (
    !accessToken.value ||
    Date.now() + refreshSkew >= tokenExpiry(accessToken.value)
  ) {
    refreshFlight ??= refresh().finally(() => {
      refreshFlight = undefined;
    });
    await refreshFlight;
  }
  if (!accessToken.value)
    throw new Error("OAuth credential has no access token");
  return accessToken.value;
}

function targetPath(path: string): string {
  // /v1/models is rewritten to the Codex backend and always carries client_version; other query params are not preserved.
  if (path === "/v1/models" || path.startsWith("/v1/models?"))
    return `/backend-api/codex/models?client_version=${version}`;
  if (path.startsWith("/v1/")) return `/backend-api/codex/${path.slice(4)}`;
  return path;
}

const server = createServer(async (request, response) => {
  try {
    if (request.headers.authorization !== `Bearer ${callerKey}` || !callerKey) {
      response.writeHead(401, { "Content-Type": "application/json" });
      response.end('{"error":"unauthorized"}');
      return;
    }
    const token = await validAccessToken();
    const body =
      request.method === "GET" || request.method === "HEAD"
        ? undefined
        : request;
    const target = new URL(targetPath(request.url ?? "/"), upstream);
    const headers = new Headers();
    for (const [name, value] of Object.entries(request.headers)) {
      if (
        value &&
        !["authorization", "host", "connection", "transfer-encoding"].includes(
          name,
        )
      )
        headers.set(name, Array.isArray(value) ? value.join(", ") : value);
    }
    headers.set("Authorization", `Bearer ${token}`);
    headers.set("ChatGPT-Account-Id", accountId(token));
    headers.set("Originator", "opencode");
    headers.set("User-Agent", `opencode/${version}`);
    headers.set("x-codex-beta-features", "remote_compaction_v2");
    headers.set(
      "session-id",
      `${process.env.GITHUB_RUN_ID ?? "local"}-${process.env.GITHUB_RUN_ATTEMPT ?? "1"}`,
    );
    const upstreamResponse = await fetch(target, {
      method: request.method,
      headers,
      body,
      duplex: "half",
    });
    response.writeHead(
      upstreamResponse.status,
      Object.fromEntries(upstreamResponse.headers),
    );
    if (upstreamResponse.body)
      Readable.fromWeb(upstreamResponse.body as never).pipe(response);
    else response.end();
  } catch (error) {
    response.writeHead(502, { "Content-Type": "application/json" });
    response.end(
      JSON.stringify({
        error: error instanceof Error ? error.message : "proxy request failed",
      }),
    );
  }
});

console.error(`openai oauth proxy refresh skew: ${refreshSkew}ms`);
server.listen(0, "127.0.0.1", () => {
  const address = server.address();
  if (address && typeof address !== "string")
    process.stdout.write(`http://127.0.0.1:${address.port}\n`);
});

for (const signal of ["SIGINT", "SIGTERM"] as const)
  process.once(signal, () =>
    server.close(async () => {
      await persistFlight;
      process.exit(0);
    }),
  );
