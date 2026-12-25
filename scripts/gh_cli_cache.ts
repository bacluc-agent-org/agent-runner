import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, readFile, rename, writeFile, unlink } from "node:fs/promises";
import { join } from "node:path";

export type CacheRecord = {
  stdout: string;
  returncode: number;
  cached_at: string;
  ttl_seconds: number;
};

export const cacheDirectory = (
  runnerTemp = process.env.RUNNER_TEMP,
): string | undefined =>
  runnerTemp ? join(runnerTemp, "gh-cli-cache") : undefined;

export const snapshotPath = (runnerTemp?: string): string | undefined => {
  const directory = cacheDirectory(runnerTemp);
  return directory && join(directory, "snapshot.json");
};

export const mutationsPath = (runnerTemp?: string): string | undefined => {
  const directory = cacheDirectory(runnerTemp);
  return directory && join(directory, "mutations.jsonl");
};

const stable = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(stable);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, item]) => [key, stable(item)]),
    );
  }
  return value;
};

export const fingerprint = (snapshot: Record<string, CacheRecord>): string =>
  createHash("sha256")
    .update(JSON.stringify(stable(snapshot)))
    .digest("hex");

export const readSnapshot = async (
  runnerTemp?: string,
): Promise<Record<string, CacheRecord>> => {
  const path = snapshotPath(runnerTemp);
  if (!path) return {};
  try {
    const value: unknown = JSON.parse(await readFile(path, "utf8"));
    if (value === null || typeof value !== "object" || Array.isArray(value))
      return {};
    return Object.fromEntries(
      Object.entries(value).filter(([, entry]) => validRecord(entry)),
    ) as Record<string, CacheRecord>;
  } catch {
    return {};
  }
};

export const writeSnapshot = async (
  snapshot: Record<string, CacheRecord>,
  runnerTemp?: string,
): Promise<void> => {
  const path = snapshotPath(runnerTemp);
  const directory = cacheDirectory(runnerTemp);
  if (!path || !directory) return;
  await mkdir(directory, { recursive: true });
  const temporary = `${path}.tmp`;
  await writeFile(temporary, JSON.stringify(snapshot), "utf8");
  await rename(temporary, path);
};

type Result = { stdout: Buffer; stderr: Buffer; status: number };
type Mutation = {
  kind: string;
  owner: string;
  repo: string;
  number?: string;
  comment_id?: string;
  body?: string;
  body_unknown?: boolean;
  resource?: string;
};

const validRecord = (value: unknown): value is CacheRecord => {
  if (value === null || typeof value !== "object" || Array.isArray(value))
    return false;
  const entry = value as Partial<CacheRecord>;
  return (
    typeof entry.stdout === "string" &&
    Number.isInteger(entry.returncode) &&
    typeof entry.cached_at === "string" &&
    Number.isFinite(Date.parse(entry.cached_at)) &&
    typeof entry.ttl_seconds === "number" &&
    Number.isFinite(entry.ttl_seconds) &&
    Number.isInteger(entry.ttl_seconds) &&
    entry.ttl_seconds >= 0
  );
};

const ttl = (): number => {
  const value = Number.parseInt(
    process.env.GH_CACHE_TTL_SECONDS ?? "86400",
    10,
  );
  return Number.isFinite(value) && value >= 0 ? value : 86400;
};

const now = (): string => new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
const normaliseRepo = (repo: string | undefined): string =>
  (repo ?? "").trim().toLowerCase();
const cachePath = (): string | undefined => snapshotPath();
const journalPath = (): string | undefined => mutationsPath();

const run = (
  backend: string,
  args: string[],
  input?: Buffer,
): Promise<Result> =>
  new Promise((resolve, reject) => {
    const child = spawn(backend, args, {
      stdio: [input ? "pipe" : "ignore", "pipe", "pipe"],
    });
    const stdout: Buffer[] = [];
    const stderr: Buffer[] = [];
    child.stdout!.on("data", (value: Buffer) => stdout.push(value));
    child.stderr!.on("data", (value: Buffer) => stderr.push(value));
    child.on("error", reject);
    child.on("close", (status) =>
      resolve({
        stdout: Buffer.concat(stdout),
        stderr: Buffer.concat(stderr),
        status: status ?? 1,
      }),
    );
    if (input) {
      child.stdin!.end(input);
    }
  });

const cacheIssue = async (
  backend: string,
  repo: string,
): Promise<string | undefined> => {
  const explicit = process.env.GH_CACHE_ISSUE?.trim();
  if (explicit) return explicit;
  if (!repo) return undefined;
  const memo = join(process.env.RUNNER_TEMP ?? "/tmp", "gh-cache-issue.json");
  try {
    const saved = JSON.parse(await readFile(memo, "utf8")) as {
      repo?: string;
      issue?: string;
    };
    if (normaliseRepo(saved.repo) === repo && saved.issue) return saved.issue;
  } catch {
    /* no memo */
  }
  const result = await run(backend, [
    "issue",
    "list",
    "-R",
    repo,
    "--search",
    "gh-cli cache in:title",
    "--json",
    "number,title",
  ]);
  if (result.status) return undefined;
  try {
    const items: unknown = JSON.parse(result.stdout.toString("utf8"));
    if (!Array.isArray(items)) return undefined;
    const found = items.find(
      (item) =>
        item &&
        typeof item === "object" &&
        (item as { title?: unknown }).title === "gh-cli cache",
    );
    const number =
      found && typeof found === "object"
        ? (found as { number?: unknown }).number
        : undefined;
    if (
      typeof number === "number" ||
      (typeof number === "string" && /^\d+$/.test(number))
    ) {
      await writeFile(
        memo,
        JSON.stringify({ repo, issue: String(number) }),
        "utf8",
      ).catch(() => undefined);
      return String(number);
    }
    return undefined;
  } catch {
    return undefined;
  }
};

const readCache = async (): Promise<Record<string, CacheRecord>> =>
  readSnapshot();
const writeIssue = async (
  backend: string,
  repo: string,
  issue: string,
  cache: Record<string, CacheRecord>,
): Promise<void> => {
  const path = join(
    process.env.RUNNER_TEMP ?? "/tmp",
    `gh-cache-${process.pid}.json`,
  );
  try {
    await writeFile(path, JSON.stringify(cache), "utf8");
    await run(backend, [
      "issue",
      "edit",
      issue,
      "-R",
      repo,
      "--body-file",
      path,
    ]);
  } finally {
    await unlink(path).catch(() => undefined);
  }
};

const readIssue = async (
  backend: string,
  repo: string,
  issue: string,
): Promise<Record<string, CacheRecord>> => {
  const result = await run(backend, [
    "issue",
    "view",
    issue,
    "-R",
    repo,
    "--json",
    "body",
    "--jq",
    ".body",
  ]);
  if (result.status) return {};
  try {
    const value: unknown = JSON.parse(result.stdout.toString("utf8"));
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    return Object.fromEntries(
      Object.entries(value).filter(([, entry]) => validRecord(entry)),
    ) as Record<string, CacheRecord>;
  } catch {
    return {};
  }
};

const endpoint = (args: string[]): string | undefined => {
  const value = args.find(
    (item, index) =>
      !item.startsWith("-") &&
      (index === 0 ||
        ![
          "-X",
          "--method",
          "-f",
          "-F",
          "--raw-field",
          "--field",
          "--input",
          "--hostname",
          "-H",
          "--header",
        ].includes(args[index - 1] ?? "")) &&
      (item.startsWith("repos/") ||
        item.startsWith("/repos/") ||
        item.startsWith("https://api.github.com/") ||
        item === "graphql" ||
        item === "/graphql"),
  );
  if (!value) return undefined;
  const clean = value
    .replace(/^https:\/\/api\.github\.com\//, "")
    .replace(/^\//, "");
  const [path, query] = clean.split("?");
  if (!query) return path.replace(/\/$/, "");
  return `${path.replace(/\/$/, "")}?${query.split("&").sort().join("&")}`;
};

const key = (args: string[], repo: string): string =>
  JSON.stringify({
    repo: normaliseRepo(repo),
    argv: args
      .map((arg) => (arg === "-q" ? "--jq" : arg))
      .map((arg, index, all) =>
        index && all[index - 1] === "api"
          ? (endpoint(all.slice(index)) ?? arg)
          : arg,
      ),
  });
const isStdin = (args: string[]): boolean =>
  args.some(
    (arg, index) =>
      ((arg === "--input" || arg === "--body-file") &&
        args[index + 1] === "-") ||
      arg === "--input=-" ||
      arg === "--body-file=-" ||
      arg.endsWith("=@-"),
  );
const readBody = (args: string[]): { body?: string; unknown: boolean } => {
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    const value = ["-f", "-F", "--raw-field", "--field", "--body"].includes(arg)
      ? args[++index]
      : arg.match(/^(?:-f|-F|--raw-field|--field|--body)=(.*)$/)?.[1];
    if (value === undefined) continue;
    if (value === "-" || value.endsWith("=@-")) return { unknown: true };
    const body = value.startsWith("body=") ? value.slice(5) : value;
    if (body.startsWith("@")) return { unknown: true };
    if (arg === "--body" || arg.startsWith("--body="))
      return { body, unknown: false };
    if (value.startsWith("body=")) return { body, unknown: false };
  }
  return { unknown: false };
};

const mutation = (args: string[]): Mutation | undefined => {
  if (args[0] !== "api") {
    if (
      ["issue", "pr"].includes(args[0] ?? "") &&
      ["edit", "comment"].includes(args[1] ?? "")
    ) {
      const number = args.find((arg, index) => index > 1 && /^\d+$/.test(arg));
      const repoIndex = args.findIndex(
        (arg) => arg === "-R" || arg === "--repo",
      );
      const repo =
        repoIndex >= 0 ? args[repoIndex + 1] : process.env.ISSUE_REPOSITORY;
      if (number && repo?.includes("/")) {
        const body = readBody(args.slice(2));
        const kind = args[1] === "comment" ? "comment_create" : "issue_update";
        return {
          kind,
          owner: repo.split("/")[0],
          repo: repo.split("/")[1],
          number,
          resource: args[0],
          ...body,
        };
      }
    }
    return undefined;
  }
  const path = endpoint(args.slice(1))?.split("?")[0]?.split("/") ?? [];
  const method = (
    args.includes("-X")
      ? args[args.indexOf("-X") + 1]
      : (args.find((arg) => arg.startsWith("-X"))?.slice(2) ??
        (args.some((arg) => arg.startsWith("-f") || arg === "-F")
          ? "POST"
          : "GET"))
  ).toUpperCase();
  if (
    path[0]?.toLowerCase() !== "repos" ||
    path.length < 5 ||
    method === "GET" ||
    method === "HEAD"
  )
    return undefined;
  const body = readBody(args.slice(1));
  if (
    path[3]?.toLowerCase() === "issues" &&
    path[4]?.toLowerCase() === "comments"
  )
    return {
      kind: "comment_update",
      owner: path[1],
      repo: path[2],
      comment_id: path[5],
      ...body,
    };
  if (
    path[3]?.toLowerCase() === "pulls" &&
    path.length === 5 &&
    ["PATCH", "PUT"].includes(method)
  )
    return {
      kind: "issue_update",
      owner: path[1],
      repo: path[2],
      number: path[4],
      resource: "pr",
      ...body,
    };
  if (
    path[3]?.toLowerCase() === "issues" &&
    path[5]?.toLowerCase() === "comments" &&
    method === "POST"
  )
    return {
      kind: "comment_create",
      owner: path[1],
      repo: path[2],
      number: path[4],
      ...body,
    };
  if (
    path[3]?.toLowerCase() === "issues" &&
    path.length === 5 &&
    ["PATCH", "PUT"].includes(method)
  )
    return {
      kind: "issue_update",
      owner: path[1],
      repo: path[2],
      number: path[4],
      ...body,
    };
  return undefined;
};

const cacheable = (args: string[]): boolean => {
  if (args[0] === "api") {
    const path = endpoint(args.slice(1));
    const method = args.find((arg) => arg === "-X" || arg === "--method")
      ? args[args.findIndex((arg) => arg === "-X" || arg === "--method") + 1]
      : args.find((arg) => arg.startsWith("-X"))?.slice(2);
    return (
      !!path &&
      path.toLowerCase() !== "graphql" &&
      (!method || ["GET", "HEAD"].includes(method.toUpperCase())) &&
      !args.some((arg) =>
        ["-f", "-F", "--raw-field", "--field", "--input"].some(
          (flag) => arg === flag || arg.startsWith(`${flag}=`),
        ),
      )
    );
  }
  return (
    (args[0] === "search" && !!args[1] && !args[1].startsWith("-")) ||
    (["issue", "pr", "run", "repo"].includes(args[0] ?? "") &&
      ["view", "list"].includes(args[1] ?? ""))
  );
};

const fresh = (entry: CacheRecord | undefined): boolean =>
  !!entry &&
  validRecord(entry) &&
  Date.parse(entry.cached_at) + entry.ttl_seconds * 1000 > Date.now();
const record = (stdout: Buffer, status: number): CacheRecord | undefined => {
  try {
    return {
      stdout: stdout.toString("utf8"),
      returncode: status,
      cached_at: now(),
      ttl_seconds: ttl(),
    };
  } catch {
    return undefined;
  }
};
const prune = (
  snapshot: Record<string, CacheRecord>,
): Record<string, CacheRecord> => {
  const result = { ...snapshot };
  while (Buffer.byteLength(JSON.stringify(result), "utf8") > 65536) {
    const oldest = Object.entries(result).sort(
      ([, left], [, right]) =>
        Date.parse(left.cached_at) - Date.parse(right.cached_at),
    )[0]?.[0];
    if (!oldest) break;
    delete result[oldest];
  }
  return result;
};
const emitJournal = async (
  change: Mutation,
  snapshot: Record<string, CacheRecord>,
): Promise<void> => {
  const path = journalPath();
  if (!path) return;
  await mkdir(join(path, ".."), { recursive: true });
  await writeFile(
    path,
    JSON.stringify({
      mutation: change,
      baseline: fingerprint(snapshot),
      recorded_at: now(),
    }) + "\n",
    { encoding: "utf8", flag: "a" },
  );
};

const applyMutation = (
  snapshot: Record<string, CacheRecord>,
  change: Mutation,
): Record<string, CacheRecord> => {
  const result = { ...snapshot };
  const prefix = `repos/${change.owner}/${change.repo}/`.toLowerCase();
  for (const cacheKey of Object.keys(result)) {
    let argv: unknown;
    try {
      argv = (JSON.parse(cacheKey) as { argv?: unknown }).argv;
    } catch {
      continue;
    }
    if (!Array.isArray(argv)) continue;
    const text = argv.join(" ").toLowerCase();
    const apiEndpoint =
      argv[0] === "api" && typeof argv[1] === "string"
        ? argv[1]
            .replace(/^https:\/\/api\.github\.com\//, "")
            .replace(/^\//, "")
            .split("?")[0]
            .replace(/\/$/, "")
        : "";
    const issueResource =
      `repos/${change.owner}/${change.repo}/issues/${change.number}`.toLowerCase();
    const prResource =
      `repos/${change.owner}/${change.repo}/pulls/${change.number}`.toLowerCase();
    const exactIssue =
      apiEndpoint === issueResource ||
      (argv[0] === "issue" &&
        argv[1] === "view" &&
        argv.includes(change.number ?? ""));
    const exactPr =
      apiEndpoint === prResource ||
      (argv[0] === "pr" &&
        argv[1] === "view" &&
        argv.includes(change.number ?? ""));
    const relatedList = text.includes("issue list") || text.includes("search ");
    if (
      change.kind === "comment_create" &&
      (apiEndpoint === `${issueResource}/comments` ||
        apiEndpoint ===
          `repos/${change.owner}/${change.repo}/issues/comments`.toLowerCase() ||
        (argv[0] === "issue" &&
          argv[1] === "comment" &&
          argv.includes(change.number ?? "")))
    )
      delete result[cacheKey];
    if (change.kind === "issue_update") {
      if (exactIssue || exactPr) {
        if (change.body !== undefined)
          result[cacheKey] = record(Buffer.from(`${change.body}\n`), 0)!;
        else delete result[cacheKey];
      } else if (relatedList) delete result[cacheKey];
    }
    if (
      change.kind === "comment_update" &&
      apiEndpoint === `${prefix}issues/comments/${change.comment_id}`
    ) {
      if (change.body !== undefined)
        result[cacheKey] = record(Buffer.from(`${change.body}\n`), 0)!;
      else delete result[cacheKey];
    }
  }
  return result;
};

const purgeMutation = (
  snapshot: Record<string, CacheRecord>,
  change: Mutation,
) =>
  applyMutation(snapshot, { ...change, body: undefined, body_unknown: true });

const readJournal = async (): Promise<
  Array<{ mutation: Mutation; baseline: string }>
> => {
  const path = journalPath();
  if (!path) return [];
  try {
    const lines = (await readFile(path, "utf8")).split("\n").filter(Boolean);
    return lines.flatMap((line) => {
      try {
        const value = JSON.parse(line) as {
          mutation?: Mutation;
          baseline?: unknown;
        };
        return value.mutation && typeof value.baseline === "string"
          ? [{ mutation: value.mutation, baseline: value.baseline }]
          : [];
      } catch {
        return [];
      }
    });
  } catch {
    return [];
  }
};

export const finalize = async (backend: string): Promise<void> => {
  const journal = await readJournal();
  if (!journal.length) return;
  const local = await readSnapshot();
  const repo = normaliseRepo(process.env.ISSUE_REPOSITORY);
  const issue = await cacheIssue(backend, repo);
  if (!issue) return;
  let remote = await readIssue(backend, repo, issue);
  for (const { mutation, baseline } of journal) {
    if (
      fingerprint(remote) === baseline ||
      fingerprint(remote) === fingerprint(local)
    ) {
      remote = { ...remote, ...local };
    } else {
      remote = purgeMutation(remote, mutation);
    }
  }
  const merged = prune(remote);
  await writeSnapshot(merged);
  await writeIssue(backend, repo, issue, merged);
  await unlink(journalPath()!).catch(() => undefined);
};

export const handle = async (
  args: string[],
  backend: string,
): Promise<Result | undefined> => {
  if (isStdin(args) || (!cacheable(args) && !mutation(args))) return undefined;
  const repo = normaliseRepo(process.env.ISSUE_REPOSITORY);
  if (!process.env.GH_CACHE_ISSUE?.trim() && !repo) return undefined;
  const issue = await cacheIssue(backend, repo);
  if (!issue) return undefined;
  const existing = await readCache();
  let hasLocal = false;
  try {
    hasLocal =
      !!snapshotPath() && (await readFile(snapshotPath()!, "utf8")) !== "";
  } catch {
    hasLocal = false;
  }
  const stored = hasLocal ? existing : await readIssue(backend, repo, issue);
  if (!hasLocal && Object.keys(stored).length)
    await writeSnapshot(stored).catch(() => undefined);
  const change = mutation(args);
  if (change) {
    const result = await run(backend, args);
    if (!result.status) {
      await emitJournal(change, stored).catch(() => undefined);
      const updated = applyMutation(stored, change);
      const pruned = prune(updated);
      await writeSnapshot(pruned).catch(() => undefined);
    }
    return result;
  }
  const cacheKey = key(args, repo);
  const entry = stored[cacheKey];
  if (fresh(entry))
    return {
      stdout: Buffer.from(entry.stdout),
      stderr: Buffer.alloc(0),
      status: entry.returncode,
    };
  const result = await run(backend, args);
  if (!result.status) {
    const value = record(result.stdout, result.status);
    if (value) {
      const updated = prune({ ...stored, [cacheKey]: value });
      await writeSnapshot(updated).catch(() => undefined);
      await writeIssue(backend, repo, issue, updated).catch(() => undefined);
    }
    return result;
  }
  if (
    entry &&
    typeof entry.stdout === "string" &&
    Number.isInteger(entry.returncode)
  )
    return {
      stdout: Buffer.from(entry.stdout),
      stderr: Buffer.alloc(0),
      status: entry.returncode,
    };
  return result;
};

if (process.argv[1]?.endsWith("gh_cli_cache.ts")) {
  const args = JSON.parse(process.env.GH_CACHE_ARGS ?? "[]") as string[];
  try {
    if (process.env.GH_CACHE_FINALIZE === "1") {
      await finalize(process.env.GH_CACHE_BACKEND ?? "gh");
      process.exit(0);
    }
    const result = await handle(args, process.env.GH_CACHE_BACKEND ?? "gh");
    process.stdout.write(
      JSON.stringify(
        result
          ? {
              handled: true,
              status: result.status,
              stdout: result.stdout.toString("base64"),
              stderr: result.stderr.toString("base64"),
            }
          : { handled: false },
      ),
    );
  } catch {
    process.stdout.write(JSON.stringify({ handled: false }));
  }
}
