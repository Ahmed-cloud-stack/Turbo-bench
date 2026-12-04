import { execFile } from "node:child_process";
import { lstat, realpath, readdir, stat } from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const MAX_COMMITS_PER_REPOSITORY = 30;
const MIN_CHANGED_LINES = 40;
const MAX_CHANGED_LINES = 800;
const MIN_CODE_FILES = 3;
const CODE_EXTENSIONS = new Set([
  ".c",
  ".cc",
  ".cpp",
  ".cs",
  ".go",
  ".h",
  ".hpp",
  ".java",
  ".js",
  ".jsx",
  ".kt",
  ".php",
  ".py",
  ".rb",
  ".rs",
  ".scala",
  ".sh",
  ".swift",
  ".ts",
  ".tsx",
]);

export type DiscoveredRepository = {
  name: string;
  relativePath: string;
  branch: string | null;
  absolutePath: string;
};

export type MinedCandidate = {
  repositoryName: string;
  relativePath: string;
  title: string;
  baseCommit: string;
  fixCommit: string;
  changedLines: number;
  codeFileCount: number;
  testFilesChanged: boolean;
};

export type RepositoryScan = {
  repository: DiscoveredRepository;
  commitsInspected: number;
  candidates: MinedCandidate[];
};

type CommitEntry = {
  hash: string;
  parent: string;
  title: string;
};

function isPathInside(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate);
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
}

async function isGitDirectory(candidate: string): Promise<boolean> {
  try {
    const gitPath = path.join(candidate, ".git");
    const gitStat = await lstat(gitPath);
    return gitStat.isDirectory();
  } catch {
    return false;
  }
}

export async function getApprovedRepositoryRoot(): Promise<string | null> {
  const configuredPath = process.env.BENCHMARK_REPO_ROOT?.trim();
  if (!configuredPath) return null;

  try {
    const root = await realpath(path.resolve(configuredPath));
    const details = await stat(root);
    if (!details.isDirectory() || root === path.parse(root).root) return null;
    return root;
  } catch {
    return null;
  }
}

async function runGit(
  repositoryPath: string,
  args: string[],
): Promise<{ stdout: string; stderr: string }> {
  return execFileAsync(
    "git",
    [
      "-c",
      "diff.external=",
      "-c",
      "core.fsmonitor=false",
      "-c",
      "core.pager=cat",
      "-c",
      "core.quotepath=true",
      "-C",
      repositoryPath,
      ...args,
    ],
    {
      encoding: "utf8",
      timeout: 15_000,
      maxBuffer: 2 * 1024 * 1024,
      env: {
        PATH: process.env.PATH,
        HOME: process.env.HOME,
        GIT_CONFIG_NOSYSTEM: "1",
        GIT_OPTIONAL_LOCKS: "0",
        GIT_TERMINAL_PROMPT: "0",
        GIT_PAGER: "cat",
        PAGER: "cat",
      },
    },
  );
}

async function getRepositoryBranch(repositoryPath: string): Promise<string | null> {
  try {
    const { stdout } = await runGit(repositoryPath, ["rev-parse", "--abbrev-ref", "HEAD"]);
    const branch = stdout.trim();
    return branch && branch !== "HEAD" ? branch : null;
  } catch {
    return null;
  }
}

export async function discoverApprovedRepositories(): Promise<{
  root: string | null;
  repositories: DiscoveredRepository[];
}> {
  const root = await getApprovedRepositoryRoot();
  if (!root) return { root: null, repositories: [] };

  const candidates: Array<{ absolutePath: string; relativePath: string; name: string }> = [];
  if (await isGitDirectory(root)) {
    candidates.push({
      absolutePath: root,
      relativePath: ".",
      name: path.basename(root),
    });
  }

  const entries = await readdir(root, { withFileTypes: true });
  for (const entry of entries) {
    if (!entry.isDirectory() || entry.isSymbolicLink()) continue;
    const absolutePath = path.join(root, entry.name);
    if (await isGitDirectory(absolutePath)) {
      candidates.push({
        absolutePath,
        relativePath: entry.name,
        name: entry.name,
      });
    }
  }

  const repositories: DiscoveredRepository[] = [];
  for (const candidate of candidates) {
    const actualPath = await realpath(candidate.absolutePath);
    if (!isPathInside(root, actualPath)) continue;
    repositories.push({
      ...candidate,
      absolutePath: actualPath,
      branch: await getRepositoryBranch(actualPath),
    });
  }

  return { root, repositories };
}

function parseCommitLog(output: string): CommitEntry[] {
  return output
    .split("\n")
    .filter(Boolean)
    .flatMap((line) => {
      const [hash, parents, ...titleParts] = line.split("\0");
      const parent = parents?.split(" ")[0];
      if (
        !hash ||
        !parent ||
        !/^[a-f0-9]{40,64}$/i.test(hash) ||
        !/^[a-f0-9]{40,64}$/i.test(parent)
      ) {
        return [];
      }
      return [
        {
          hash,
          parent,
          title: titleParts.join("\0").replace(/[\u0000-\u001f\u007f]/g, " ").trim(),
        },
      ];
    });
}

function isTestPath(filePath: string): boolean {
  const normalized = filePath.toLowerCase().replaceAll("\\", "/");
  return (
    /(^|\/)(__tests__|tests?|spec)(\/|$)/.test(normalized) ||
    /(^|[._-])(test|spec)\.[^/]+$/.test(normalized)
  );
}

export async function scanRepository(
  root: string,
  repository: DiscoveredRepository,
): Promise<RepositoryScan> {
  const actualPath = await realpath(repository.absolutePath);
  if (!isPathInside(root, actualPath) || !(await isGitDirectory(actualPath))) {
    throw new Error("Repository is no longer inside the approved root.");
  }

  const { stdout: logOutput } = await runGit(actualPath, [
    "log",
    "--branches",
    `--max-count=${MAX_COMMITS_PER_REPOSITORY}`,
    "--format=%H%x00%P%x00%s",
  ]);
  const commits = parseCommitLog(logOutput);
  const candidates: MinedCandidate[] = [];

  for (const commit of commits) {
    const { stdout: numstatOutput } = await runGit(actualPath, [
      "--no-pager",
      "diff",
      "--no-ext-diff",
      "--no-textconv",
      "--numstat",
      "--no-renames",
      commit.parent,
      commit.hash,
      "--",
    ]);
    let changedLines = 0;
    let codeFileCount = 0;
    let testFilesChanged = false;

    for (const line of numstatOutput.split("\n")) {
      if (!line) continue;
      const [added, removed, filePath] = line.split("\t");
      if (!filePath) continue;
      const extension = path.posix.extname(filePath.toLowerCase());
      if (!CODE_EXTENSIONS.has(extension)) continue;

      codeFileCount += 1;
      if (isTestPath(filePath)) testFilesChanged = true;
      if (added !== "-" && removed !== "-") {
        changedLines += Number(added) + Number(removed);
      }
    }

    if (
      codeFileCount < MIN_CODE_FILES ||
      changedLines < MIN_CHANGED_LINES ||
      changedLines > MAX_CHANGED_LINES
    ) {
      continue;
    }

    candidates.push({
      repositoryName: repository.name,
      relativePath: repository.relativePath,
      title: commit.title || "Untitled commit",
      baseCommit: commit.parent,
      fixCommit: commit.hash,
      changedLines,
      codeFileCount,
      testFilesChanged,
    });
  }

  return {
    repository: { ...repository, absolutePath: actualPath },
    commitsInspected: commits.length,
    candidates,
  };
}
