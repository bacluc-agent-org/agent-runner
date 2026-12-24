import { spawnSync } from "node:child_process";

type Issue = {
  number: number;
  title: string;
  labels: unknown[];
  url: string;
};

const repository = process.env.ISSUE_REPOSITORY;
const titleIndex = process.argv.indexOf("--title");
const title = titleIndex >= 0 ? process.argv[titleIndex + 1] : undefined;
const create = process.argv.includes("--create");

function fail(message: string): never {
  process.stderr.write(`${message}\n`);
  process.exit(1);
}

if (!repository || !title || !title.trim() || title.includes("\n")) {
  fail("A non-empty canonical title and ISSUE_REPOSITORY are required");
}

const listed = spawnSync(
  "gh",
  [
    "issue",
    "list",
    "-R",
    repository,
    "--state",
    "open",
    "--search",
    `${title} in:title`,
    "--json",
    "number,title,labels,url",
  ],
  { encoding: "utf8" },
);

if (listed.error || listed.status !== 0) {
  fail("Issue discovery failed");
}

let issues: unknown;
try {
  issues = JSON.parse(listed.stdout);
} catch {
  fail("Issue discovery returned malformed JSON");
}

if (
  !Array.isArray(issues) ||
  issues.length >= 30 ||
  issues.some(
    (issue) =>
      !issue ||
      typeof issue !== "object" ||
      !Number.isInteger((issue as Record<string, unknown>).number) ||
      typeof (issue as Record<string, unknown>).title !== "string" ||
      !Array.isArray((issue as Record<string, unknown>).labels) ||
      typeof (issue as Record<string, unknown>).url !== "string",
  )
) {
  fail("Issue discovery output was incomplete or invalid");
}

const exact = (issues as Issue[]).find((issue) => issue.title === title);
if (exact) {
  process.stdout.write(
    `${JSON.stringify({ action: "reuse", issue: exact })}\n`,
  );
  process.exit(0);
}

if (!create) {
  process.stdout.write(`${JSON.stringify({ action: "missing" })}\n`);
  process.exit(0);
}

const created = spawnSync(
  "gh",
  ["issue", "create", "-R", repository, "--title", title],
  { encoding: "utf8" },
);
if (created.error || created.status !== 0) {
  fail("Issue creation failed");
}

process.stdout.write(
  `${JSON.stringify({ action: "create", url: created.stdout.trim() })}\n`,
);
