import { createHash } from "node:crypto";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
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
    return value !== null && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, CacheRecord>)
      : {};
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
