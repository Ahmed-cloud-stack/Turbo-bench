import { createRequire } from "node:module";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { execFileSync, spawn } from "node:child_process";
import { Router, type IRouter, type Request, type Response } from "express";

const require = createRequire(import.meta.url);
const { DatabaseSync } = require("node:sqlite") as {
  DatabaseSync: new (path: string) => {
    exec: (sql: string) => void;
    prepare: (sql: string) => {
      run: (...args: unknown[]) => unknown;
      get: (...args: unknown[]) => Record<string, unknown> | undefined;
      all: (...args: unknown[]) => Array<Record<string, unknown>>;
    };
  };
};

const router: IRouter = Router();

const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..", "..", "..");
const ENV_PATH = path.resolve(process.env["FACTORY_ENV_PATH"] || path.join(REPO_ROOT, ".env"));
const DB_PATH = path.resolve(
  process.env["FACTORY_DB_PATH"] || path.join(REPO_ROOT, "data", "factory.db"),
);
const SCRATCH_ROOT = path.resolve(process.env["FACTORY_SCRATCH_DIR"] || path.join(REPO_ROOT, "scratch"));
const TASKS_ROOT = path.resolve(process.env["FACTORY_TASKS_DIR"] || path.join(REPO_ROOT, "tasks"));
const EXPORTS_ROOT = path.resolve(process.env["FACTORY_EXPORTS_DIR"] || path.join(REPO_ROOT, "exports"));
const EXEMPLARS_ROOT = path.resolve(
  process.env["FACTORY_EXEMPLARS_DIR"] || path.join(REPO_ROOT, "exemplars"),
);

const STEPS_CATALOG = [
  { step: 1, stage: "DESIGNING", label: "Generate concepts" },
  { step: 2, stage: "DESIGNING", label: "Review and rank concepts" },
  { step: 3, stage: "DESIGNING", label: "Select strongest concept" },
  { step: 4, stage: "BUILDING", label: "Checkpoint Spec (instruction.md, task.toml)" },
  { step: 5, stage: "BUILDING", label: "Checkpoint Reference (reference.py, solve.sh)" },
  { step: 6, stage: "BUILDING", label: "Checkpoint Defect (deployed_program.py, samples)" },
  { step: 7, stage: "BUILDING", label: "Checkpoint Cases Pass-1 (compact suite)" },
  { step: 8, stage: "VERIFYING", label: "Pass-2 Stress Cases (post-Oracle)" },
  { step: 9, stage: "VERIFYING", label: "Build Mutation Suite" },
  { step: 10, stage: "VERIFYING", label: "Checkpoint Verifier (verify.py, test.sh)" },
  { step: 11, stage: "VERIFYING", label: "Run Clean Oracle (x2)" },
  { step: 12, stage: "VERIFYING", label: "Run Clean NOP (x2)" },
  { step: 13, stage: "VERIFYING", label: "Run Package Audit & Fixture Matrix" },
  { step: 14, stage: "VERIFYING", label: "Freeze Artifact SHA-256 Hashes" },
  { step: 15, stage: "CALIBRATING", label: "Run Isolated Blind Trials" },
  { step: 16, stage: "CALIBRATING", label: "Run Critic-Fixer & Difficulty Auditors" },
  { step: 17, stage: "CALIBRATING", label: "Evaluate Mutation Kill Floor" },
  { step: 18, stage: "HARDENING", label: "Enforce Hard QUALIFY Gate" },
  { step: 19, stage: "QUALIFIED", label: "Write qc_evidence.json & Package" },
  { step: 20, stage: "QUALIFIED", label: "Commit, Archive & Export .zip" },
];

interface SqliteDb {
  exec: (sql: string) => void;
  prepare: (sql: string) => {
    run: (...args: unknown[]) => unknown;
    get: (...args: unknown[]) => Record<string, unknown> | undefined;
    all: (...args: unknown[]) => Array<Record<string, unknown>>;
  };
}

let _db: SqliteDb | null = null;

function getDb(): SqliteDb {
  if (_db) return _db;
  fs.mkdirSync(path.dirname(DB_PATH), { recursive: true });
  const db = new DatabaseSync(DB_PATH) as SqliteDb;
  db.exec(`
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA foreign_keys=ON;

    CREATE TABLE IF NOT EXISTS batches (
      batch_id TEXT PRIMARY KEY,
      batch_name TEXT NOT NULL,
      domain TEXT NOT NULL DEFAULT 'Mixed',
      generate_candidates INTEGER NOT NULL DEFAULT 10,
      target_qualified INTEGER NOT NULL DEFAULT 3,
      max_revisions INTEGER NOT NULL DEFAULT 6,
      concurrent_design INTEGER NOT NULL DEFAULT 2,
      concurrent_builders INTEGER NOT NULL DEFAULT 2,
      calibration_workers INTEGER NOT NULL DEFAULT 3,
      perf_graders INTEGER NOT NULL DEFAULT 1,
      max_runtime_sec INTEGER NOT NULL DEFAULT 86400,
      max_token_budget INTEGER NOT NULL DEFAULT 5000000,
      max_cost_usd REAL NOT NULL DEFAULT 50.0,
      repository_name TEXT NOT NULL DEFAULT 'harbor-tasks',
      model_profile TEXT NOT NULL DEFAULT 'sensenova-6.8',
      blind_models_csv TEXT NOT NULL DEFAULT '',
      proxy_models_csv TEXT NOT NULL DEFAULT '',
      auto_package INTEGER NOT NULL DEFAULT 1,
      auto_zip INTEGER NOT NULL DEFAULT 1,
      auto_git_push INTEGER NOT NULL DEFAULT 0,
      custom_grade_cmd TEXT NOT NULL DEFAULT '',
      tokens_used INTEGER NOT NULL DEFAULT 0,
      prompt_tokens INTEGER NOT NULL DEFAULT 0,
      completion_tokens INTEGER NOT NULL DEFAULT 0,
      estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
      status TEXT NOT NULL DEFAULT 'RUNNING',
      stop_reason TEXT NOT NULL DEFAULT '',
      elapsed_sec REAL NOT NULL DEFAULT 0.0,
      idea_template TEXT NOT NULL DEFAULT '',
      started_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS tasks (
      task_id TEXT PRIMARY KEY,
      batch_id TEXT NOT NULL DEFAULT '',
      task_name TEXT NOT NULL UNIQUE,
      domain TEXT NOT NULL DEFAULT 'Systems',
      concept_summary TEXT NOT NULL DEFAULT '',
      concepts_considered_json TEXT NOT NULL DEFAULT '[]',
      difficulty_clusters_json TEXT NOT NULL DEFAULT '[]',
      version INTEGER NOT NULL DEFAULT 1,
      max_revisions INTEGER NOT NULL DEFAULT 6,
      current_step INTEGER NOT NULL DEFAULT 1,
      stage TEXT NOT NULL DEFAULT 'WAITING',
      frozen_hashes_json TEXT NOT NULL DEFAULT '{}',
      oracle_reward INTEGER,
      nop_reward INTEGER,
      blind_pass_count INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'ACTIVE',
      ranking_score REAL NOT NULL DEFAULT 0.0,
      ranking_breakdown_json TEXT NOT NULL DEFAULT '{}',
      design_novelty REAL NOT NULL DEFAULT 0.0,
      mutation_killed INTEGER NOT NULL DEFAULT 0,
      mutation_total INTEGER NOT NULL DEFAULT 0,
      ref_runtime_margin REAL NOT NULL DEFAULT 1.0,
      solve_rate_prelim REAL NOT NULL DEFAULT 0.0,
      solve_rate_critic REAL NOT NULL DEFAULT 0.0,
      best_check_fraction REAL NOT NULL DEFAULT 0.0,
      failure_family_diversity INTEGER NOT NULL DEFAULT 0,
      patch_convergence REAL NOT NULL DEFAULT 0.0,
      red_team_recall REAL NOT NULL DEFAULT 0.0,
      ambiguity_failures INTEGER NOT NULL DEFAULT 0,
      package_quality REAL NOT NULL DEFAULT 0.0,
      proxy_results_json TEXT NOT NULL DEFAULT '[]',
      mutation_results_json TEXT NOT NULL DEFAULT '[]',
      hardening_history_json TEXT NOT NULL DEFAULT '[]',
      retirement_json TEXT NOT NULL DEFAULT '{}',
      step_timings_json TEXT NOT NULL DEFAULT '{}',
      checkpoint_json TEXT NOT NULL DEFAULT '{}',
      oracle_runs_json TEXT NOT NULL DEFAULT '[]',
      nop_runs_json TEXT NOT NULL DEFAULT '[]',
      fixture_results_json TEXT NOT NULL DEFAULT '[]',
      auditor_results_json TEXT NOT NULL DEFAULT '{}',
      qc_evidence_json TEXT NOT NULL DEFAULT '{}',
      step_started_at TEXT NOT NULL DEFAULT '',
      builder_slot TEXT NOT NULL DEFAULT '',
      tokens_used INTEGER NOT NULL DEFAULT 0,
      estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
      branch_name TEXT NOT NULL DEFAULT '',
      commit_sha TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS task_artifacts (
      task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
      scratch_dir TEXT NOT NULL DEFAULT '',
      package_dir TEXT NOT NULL DEFAULT '',
      archive_path TEXT NOT NULL DEFAULT '',
      reject_reason TEXT NOT NULL DEFAULT '',
      audit_report_json TEXT NOT NULL DEFAULT '{}',
      useful_components_json TEXT NOT NULL DEFAULT '[]',
      package_files_json TEXT NOT NULL DEFAULT '[]'
    );

    CREATE TABLE IF NOT EXISTS solver_runs (
      run_id TEXT PRIMARY KEY,
      task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
      version INTEGER NOT NULL,
      slot TEXT NOT NULL,
      model_name TEXT NOT NULL DEFAULT '',
      reward INTEGER NOT NULL DEFAULT 0,
      checks_passed INTEGER NOT NULL DEFAULT 0,
      checks_failed INTEGER NOT NULL DEFAULT 0,
      failure_family TEXT NOT NULL DEFAULT 'none',
      patch_lines INTEGER NOT NULL DEFAULT 0,
      run_status TEXT NOT NULL DEFAULT 'COMPLETED',
      duration_sec REAL NOT NULL DEFAULT 0.0,
      raw_logs TEXT NOT NULL DEFAULT '',
      trajectory TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS diagnostics (
      diag_id TEXT PRIMARY KEY,
      task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
      version INTEGER NOT NULL,
      slot TEXT NOT NULL,
      was_requirement_public INTEGER NOT NULL DEFAULT 1,
      was_substantive_repair INTEGER NOT NULL DEFAULT 1,
      identical_failure_cluster TEXT NOT NULL DEFAULT '',
      symptom TEXT NOT NULL DEFAULT '',
      intervention TEXT NOT NULL DEFAULT '',
      root_cause TEXT NOT NULL,
      hardening_clusters_added TEXT NOT NULL DEFAULT '[]',
      was_effective INTEGER,
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS interventions (
      intervention_id TEXT PRIMARY KEY,
      task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
      version_from INTEGER NOT NULL,
      version_to INTEGER NOT NULL,
      symptom TEXT NOT NULL,
      intervention_type TEXT NOT NULL,
      intervention_summary TEXT NOT NULL,
      clusters_added_json TEXT NOT NULL DEFAULT '[]',
      solve_rate_before REAL,
      solve_rate_after REAL,
      outcome TEXT NOT NULL DEFAULT 'PENDING',
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS learned_patterns (
      pattern_id TEXT PRIMARY KEY,
      category TEXT NOT NULL,
      pattern_description TEXT NOT NULL,
      rule_prompt TEXT NOT NULL,
      symptom TEXT NOT NULL DEFAULT '',
      intervention_template TEXT NOT NULL DEFAULT '',
      times_triggered INTEGER NOT NULL DEFAULT 1,
      success_count INTEGER NOT NULL DEFAULT 0,
      fail_count INTEGER NOT NULL DEFAULT 0,
      weight_score REAL NOT NULL DEFAULT 1.0,
      last_outcome_at TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS worker_jobs (
      job_id TEXT PRIMARY KEY,
      batch_id TEXT NOT NULL DEFAULT '',
      task_id TEXT NOT NULL DEFAULT '',
      worker_pool TEXT NOT NULL,
      worker_slot TEXT NOT NULL,
      role TEXT NOT NULL,
      step INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'QUEUED',
      detail TEXT NOT NULL DEFAULT '',
      started_at TEXT NOT NULL,
      finished_at TEXT NOT NULL DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS activity_logs (
      log_id INTEGER PRIMARY KEY AUTOINCREMENT,
      batch_id TEXT NOT NULL DEFAULT '',
      task_id TEXT NOT NULL DEFAULT '',
      step INTEGER NOT NULL DEFAULT 0,
      level TEXT NOT NULL DEFAULT 'INFO',
      message TEXT NOT NULL,
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS accepted_exemplars (
      exemplar_id TEXT PRIMARY KEY,
      task_name TEXT NOT NULL UNIQUE,
      domain TEXT NOT NULL DEFAULT 'Systems',
      source TEXT NOT NULL DEFAULT 'gdrive',
      drive_folder_id TEXT NOT NULL DEFAULT '',
      drive_file_id TEXT NOT NULL DEFAULT '',
      local_dir TEXT NOT NULL DEFAULT '',
      instruction_excerpt TEXT NOT NULL DEFAULT '',
      format_blueprint TEXT NOT NULL DEFAULT '',
      difficulty_clusters_json TEXT NOT NULL DEFAULT '[]',
      file_list_json TEXT NOT NULL DEFAULT '[]',
      imported_at TEXT NOT NULL
    );
  `);

  const batchCols = db
    .prepare(`PRAGMA table_info(batches)`)
    .all()
    .map((r) => String(r.name));
  if (!batchCols.includes("idea_template")) {
    db.exec(`ALTER TABLE batches ADD COLUMN idea_template TEXT NOT NULL DEFAULT ''`);
  }

  const taskCols = db
    .prepare(`PRAGMA table_info(tasks)`)
    .all()
    .map((r) => String(r.name));
  const ensureTaskCol = (name: string, ddl: string) => {
    if (!taskCols.includes(name)) {
      db.exec(`ALTER TABLE tasks ADD COLUMN ${name} ${ddl}`);
      taskCols.push(name);
    }
  };
  ensureTaskCol("step_timings_json", "TEXT NOT NULL DEFAULT '{}'");
  ensureTaskCol("checkpoint_json", "TEXT NOT NULL DEFAULT '{}'");
  ensureTaskCol("oracle_runs_json", "TEXT NOT NULL DEFAULT '[]'");
  ensureTaskCol("nop_runs_json", "TEXT NOT NULL DEFAULT '[]'");
  ensureTaskCol("fixture_results_json", "TEXT NOT NULL DEFAULT '[]'");
  ensureTaskCol("auditor_results_json", "TEXT NOT NULL DEFAULT '{}'");
  ensureTaskCol("qc_evidence_json", "TEXT NOT NULL DEFAULT '{}'");
  ensureTaskCol("step_started_at", "TEXT NOT NULL DEFAULT ''");
  ensureTaskCol("builder_slot", "TEXT NOT NULL DEFAULT ''");

  const patternCols = db
    .prepare(`PRAGMA table_info(learned_patterns)`)
    .all()
    .map((r) => String(r.name));
  const ensurePatternCol = (name: string, ddl: string) => {
    if (!patternCols.includes(name)) {
      db.exec(`ALTER TABLE learned_patterns ADD COLUMN ${name} ${ddl}`);
      patternCols.push(name);
    }
  };
  ensurePatternCol("fail_count", "INTEGER NOT NULL DEFAULT 0");
  ensurePatternCol("weight_score", "REAL NOT NULL DEFAULT 1.0");
  ensurePatternCol("last_outcome_at", "TEXT NOT NULL DEFAULT ''");

  // Crash recovery on startup: close ghost RUNNING jobs and mark stale RUNNING batches PAUSED
  const now = utcNow();
  db.prepare(
    `UPDATE worker_jobs SET status = 'INTERRUPTED', finished_at = ? WHERE status IN ('RUNNING', 'QUEUED')`,
  ).run(now);
  db.prepare(
    `UPDATE batches SET status = 'PAUSED', stop_reason = 'Recovered from server restart — click Resume to continue.', updated_at = ? WHERE status = 'RUNNING'`,
  ).run(now);

  _db = db;
  return db;
}

function utcNow(): string {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
}

function localHms(): string {
  return new Date().toTimeString().slice(0, 8);
}

function parseDotEnv(): Record<string, string> {
  const out: Record<string, string> = {};
  const target = fs.existsSync(ENV_PATH) ? ENV_PATH : path.join(REPO_ROOT, ".env.example");
  if (!fs.existsSync(target)) return out;
  const lines = fs.readFileSync(target, "utf8").split(/\r?\n/);
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const idx = trimmed.indexOf("=");
    if (idx <= 0) continue;
    const k = trimmed.slice(0, idx).trim();
    let v = trimmed.slice(idx + 1).trim();
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
      v = v.slice(1, -1);
    }
    out[k] = v;
  }
  return out;
}

function writeDotEnv(updates: Record<string, string>): void {
  const current = parseDotEnv();
  const merged = { ...current, ...updates };
  const lines = Object.entries(merged).map(([k, v]) => `${k}=${v.replace(/[\r\n]/g, "")}`);
  fs.writeFileSync(ENV_PATH, `${lines.join("\n")}\n`, "utf8");
  for (const [k, v] of Object.entries(updates)) {
    process.env[k] = v;
  }
}

function envStr(key: string, fallback: string): string {
  const fileVals = parseDotEnv();
  return (process.env[key] ?? fileVals[key] ?? fallback).trim();
}

function envInt(key: string, fallback: number): number {
  const n = Number.parseInt(envStr(key, String(fallback)), 10);
  return Number.isFinite(n) ? n : fallback;
}

function envFloat(key: string, fallback: number): number {
  const n = Number.parseFloat(envStr(key, String(fallback)));
  return Number.isFinite(n) ? n : fallback;
}

function envBool(key: string, fallback: boolean): boolean {
  const v = envStr(key, fallback ? "true" : "false").toLowerCase();
  return v === "1" || v === "true" || v === "yes" || v === "on";
}

function listApiKeys(): string[] {
  const keys: string[] = [];
  const seen = new Set<string>();
  const push = (raw: string) => {
    const k = raw.trim().replace(/^["']|["']$/g, "");
    if (k && !k.includes("••••") && !seen.has(k)) {
      seen.add(k);
      keys.push(k);
    }
  };
  const multi = envStr("OPENAI_API_KEYS", "");
  if (multi) {
    for (const part of multi.split(/[\s,;]+/)) push(part);
  }
  push(envStr("OPENAI_API_KEY", ""));
  for (let i = 1; i <= 15; i++) {
    push(envStr(`OPENAI_API_KEY_${i}`, ""));
  }
  return keys;
}

function maskSecret(val: string): string {
  const c = val.trim();
  if (!c) return "";
  if (c.length <= 8) return "••••••••";
  return `${c.slice(0, 4)}••••${c.slice(-4)}`;
}

function checkInfraPreflight() {
  const customCmd = envStr("CUSTOM_GRADE_CMD", "");
  if (customCmd) {
    return { ok: true, mode: "custom_grade_cmd", detail: `CUSTOM_GRADE_CMD active: ${customCmd}` };
  }
  const hasWhich = (bin: string) => {
    try {
      execFileSync(process.platform === "win32" ? "where.exe" : "which", [bin], { stdio: "ignore" });
      return true;
    } catch {
      return false;
    }
  };
  const hasDocker = hasWhich("docker");
  const hasHarbor = hasWhich("harbor");
  if (hasDocker && hasHarbor) {
    return { ok: true, mode: "harbor_docker", detail: "Docker + Harbor CLI available" };
  }
  const missing = [!hasDocker ? "docker" : "", !hasHarbor ? "harbor" : ""].filter(Boolean).join(", ");
  return {
    ok: false,
    mode: "unavailable",
    detail: `Infra preflight failed: missing ${missing} and CUSTOM_GRADE_CMD is unset. Configure CUSTOM_GRADE_CMD (e.g. python3 engine/local_grader.py {task_dir} {agent_mode}) for local/CI grading.`,
  };
}

function readSettings() {
  const keys = listApiKeys();
  const keyCap = Math.max(1, Math.min(8, keys.length || 2));
  const apiKey = keys[0] || "";
  return {
    OPENAI_BASE_URL: envStr("OPENAI_BASE_URL", "https://token.sensenova.ai/v1"),
    has_openai_api_key: Boolean(apiKey) || envBool("FACTORY_MOCK_LLM", false) || envStr("OPENAI_BASE_URL", "").startsWith("mock://"),
    openai_api_key_masked: maskSecret(apiKey),
    api_key_pool_size: keys.length,
    api_key_pool_masked: keys.map((k) => maskSecret(k)),
    MODEL_PROFILE: envStr("MODEL_PROFILE", "sensenova-6.8"),
    DESIGN_MODEL: envStr("DESIGN_MODEL", "sensenova-6.8-flash"),
    MAIN_MODEL: envStr("MAIN_MODEL", "sensenova-6.8-flash"),
    TEST_AGENT_MODEL: envStr("TEST_AGENT_MODEL", "sensenova-6.8-flash"),
    BLIND_SOLVER_MODELS: envStr(
      "BLIND_SOLVER_MODELS",
      "sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash",
    ),
    PROXY_MODELS: envStr("PROXY_MODELS", "sensenova-6.8-flash-lite"),
    TARGET_DOMAIN: envStr("TARGET_DOMAIN", "Mixed"),
    GENERATE_CANDIDATES: Math.max(1, envInt("GENERATE_CANDIDATES", 4)),
    TARGET_BATCH_SIZE: Math.max(1, envInt("TARGET_BATCH_SIZE", 2)),
    MAX_REVISIONS_PER_TASK: Math.max(1, envInt("MAX_REVISIONS_PER_TASK", 4)),
    CONCURRENT_DESIGN_WORKERS: Math.max(1, Math.min(keyCap, envInt("CONCURRENT_DESIGN_WORKERS", 2))),
    CONCURRENT_BUILDERS: Math.max(1, Math.min(8, envInt("CONCURRENT_BUILDERS", 2))),
    CALIBRATION_WORKERS: Math.max(1, Math.min(8, envInt("CALIBRATION_WORKERS", 2))),
    PERFORMANCE_GRADERS: Math.max(1, envInt("PERFORMANCE_GRADERS", 3)),
    MAX_RUNTIME_HOURS: Math.max(0.1, envFloat("MAX_RUNTIME_HOURS", 24)),
    MAX_TOKEN_BUDGET: Math.max(10000, envInt("MAX_TOKEN_BUDGET", 5000000)),
    MAX_COST_USD: Math.max(0.5, envFloat("MAX_COST_USD", 50.0)),
    REPOSITORY_NAME: envStr("REPOSITORY_NAME", "harbor-tasks"),
    AUTO_PACKAGE: envBool("AUTO_PACKAGE", true),
    AUTO_ZIP: envBool("AUTO_ZIP", true),
    AUTO_GIT_PUSH: envBool("AUTO_GIT_PUSH", false),
    CUSTOM_GRADE_CMD: envStr("CUSTOM_GRADE_CMD", ""),
    BUILD_TEAM_MODE: envStr("BUILD_TEAM_MODE", "parallel"),
    MUTATION_KILL_FLOOR: envFloat("MUTATION_KILL_FLOOR", 0.67),
    BLIND_PASS_THRESHOLD: envFloat("BLIND_PASS_THRESHOLD", 0.34),
    CRITIC_PASS_THRESHOLD: envFloat("CRITIC_PASS_THRESHOLD", 0.5),
    STALL_TIMEOUT_SEC: envInt("STALL_TIMEOUT_SEC", 300),
    LLM_TIMEOUT_SEC: envInt("LLM_TIMEOUT_SEC", 120),
    IDEA_TEMPLATE: envStr("IDEA_TEMPLATE", ""),
    FACTORY_MOCK_LLM: envBool("FACTORY_MOCK_LLM", false),
  };
}

function logActivity(
  message: string,
  opts: { batchId?: string; taskId?: string; step?: number; level?: string } = {},
) {
  const db = getDb();
  const level = ["INFO", "SUCCESS", "WARN", "ERROR"].includes(opts.level || "")
    ? (opts.level as string)
    : "INFO";
  const formatted = message.startsWith("[") ? message : `[${localHms()}] ${message}`;
  db.prepare(
    `INSERT INTO activity_logs (batch_id, task_id, step, level, message, created_at) VALUES (?, ?, ?, ?, ?, ?)`,
  ).run(opts.batchId || "", opts.taskId || "", opts.step || 0, level, formatted.slice(0, 2000), utcNow());
}

function dirSizeBytes(dir: string): number {
  if (!fs.existsSync(dir)) return 0;
  let total = 0;
  const stack = [dir];
  while (stack.length) {
    const cur = stack.pop()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(cur, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const full = path.join(cur, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else if (ent.isFile()) {
        try {
          total += fs.statSync(full).size;
        } catch {
          // ignore
        }
      }
    }
  }
  return total;
}

let _diskCacheBytes = 0;
let _diskCacheAt = 0;
function cachedDiskUsageBytes(): number {
  const now = Date.now();
  if (now - _diskCacheAt < 15_000 && _diskCacheBytes >= 0) return _diskCacheBytes;
  _diskCacheAt = now;
  _diskCacheBytes =
    dirSizeBytes(path.dirname(DB_PATH)) +
    dirSizeBytes(SCRATCH_ROOT) +
    dirSizeBytes(TASKS_ROOT) +
    dirSizeBytes(EXPORTS_ROOT);
  return _diskCacheBytes;
}

function liveBatchElapsedSec(batch: Record<string, unknown> | null | undefined, workerActive: boolean): number {
  if (!batch) return 0;
  const stored = Number(batch.elapsed_sec || 0);
  const status = String(batch.status || "").toUpperCase();
  if (!workerActive || status !== "RUNNING") return stored;
  // When stored==0, anchor to started_at so token usage updates to updated_at don't reset Runtime to 0s.
  const anchorRaw = stored > 0 ? batch.updated_at : (batch.started_at || batch.updated_at);
  const anchorMs = Date.parse(String(anchorRaw || ""));
  if (!Number.isFinite(anchorMs)) return stored;
  return Math.max(0, Math.round((stored + Math.max(0, (Date.now() - anchorMs) / 1000)) * 10) / 10);
}

class NodeAutopilotController {
  active = false;
  mode = "IDLE";
  status_label = "IDLE";
  current_batch_id = "";
  current_task_id = "";
  current_step = 0;
  current_action = "Idle — configure batch parameters and click Start 24/7 Autopilot.";
  last_error = "";
  private aborted = false;
  private continuous = true;
  private loopRunning = false;
  private pythonChild: ReturnType<typeof spawn> | null = null;

  private killPythonFunnel(reason = "stopped") {
    const child = this.pythonChild;
    this.pythonChild = null;
    if (child && !child.killed) {
      try {
        child.kill("SIGTERM");
      } catch {
        // ignore
      }
      setTimeout(() => {
        try {
          if (!child.killed) child.kill("SIGKILL");
        } catch {
          // ignore
        }
      }, 1000);
      logActivity(`Python funnel ${reason}.`, { level: "WARN" });
    }
    this.killOrphanFunnelProcesses();
  }

  private killOrphanFunnelProcesses() {
    try {
      if (process.platform === "win32") {
        execFileSync(
          "powershell.exe",
          [
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | Where-Object { $_.CommandLine -match 'engine\\.orchestrator' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
          ],
          { stdio: "ignore", timeout: 5000 },
        );
      } else {
        execFileSync("pkill", ["-f", "engine\\.orchestrator"], { stdio: "ignore", timeout: 3000 });
      }
    } catch {
      // no orphan processes found
    }
  }

  private sweepStaleWorkerJobs(batchId = "", reason = "operator stop") {
    const db = getDb();
    const now = utcNow();
    const suffix = ` [${reason}]`;
    if (batchId) {
      db.prepare(
        `UPDATE worker_jobs
         SET status = 'INTERRUPTED', finished_at = ?,
             detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ?, 1, 400) END
         WHERE batch_id = ? AND status IN ('RUNNING', 'QUEUED')`,
      ).run(now, `%${reason}%`, suffix, batchId);
    } else {
      db.prepare(
        `UPDATE worker_jobs
         SET status = 'INTERRUPTED', finished_at = ?,
             detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ?, 1, 400) END
         WHERE status IN ('RUNNING', 'QUEUED')`,
      ).run(now, `%${reason}%`, suffix);
    }
  }

  getStatus() {
    const db = getDb();
    const jobs = this.current_batch_id
      ? db
          .prepare(`SELECT * FROM worker_jobs WHERE batch_id = ? ORDER BY started_at DESC LIMIT 60`)
          .all(this.current_batch_id)
      : db.prepare(`SELECT * FROM worker_jobs ORDER BY started_at DESC LIMIT 60`).all();
    const activeJobs = jobs.filter((j) => j.status === "RUNNING");
    return {
      active: this.active,
      mode: this.mode,
      status_label: this.status_label,
      current_batch_id: this.current_batch_id,
      current_task_id: this.current_task_id,
      current_step: this.current_step,
      current_action: this.current_action,
      last_error: this.last_error,
      active_worker_count: activeJobs.length,
      pool_counts: {
        design: activeJobs.filter((j) => j.worker_pool === "design").length,
        builder: activeJobs.filter((j) => j.worker_pool === "builder").length,
        calibration: activeJobs.filter((j) => j.worker_pool === "calibration").length,
      },
      worker_jobs: jobs.slice(0, 30),
    };
  }

  stop() {
    const wasActive = this.active;
    const batchId = this.current_batch_id;
    this.aborted = true;
    this.active = false;
    this.continuous = false;
    this.loopRunning = false;
    this.mode = "IDLE";
    this.status_label = "STOPPED";
    this.current_action = "Paused by operator — batch state preserved in SQLite WAL.";
    if (batchId) {
      const db = getDb();
      const row = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId);
      const elapsed = liveBatchElapsedSec(row as Record<string, unknown> | undefined, true);
      db.prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, elapsed_sec = ?, updated_at = ? WHERE batch_id = ?`)
        .run("Paused by operator", elapsed, utcNow(), batchId);
    }
    this.killPythonFunnel("killed by operator stop");
    this.sweepStaleWorkerJobs(batchId, "operator stop");
    if (batchId && wasActive) {
      logActivity("Autopilot stopped by operator.", { batchId, level: "WARN" });
    }
    this.current_task_id = "";
    return this.getStatus();
  }

  reset() {
    this.aborted = true;
    this.active = false;
    this.continuous = false;
    this.loopRunning = false;
    this.mode = "IDLE";
    this.status_label = "IDLE";
    this.killPythonFunnel("killed by operator reset");

    const db = getDb();
    const now = utcNow();
    const latest =
      (this.current_batch_id &&
        db.prepare(`SELECT batch_id FROM batches WHERE batch_id = ?`).get(this.current_batch_id)) ||
      db.prepare(`SELECT batch_id FROM batches ORDER BY started_at DESC, updated_at DESC LIMIT 1`).get();
    const batchId = latest ? String(latest.batch_id) : "";
    const removed = Number(db.prepare(`SELECT COUNT(*) AS cnt FROM tasks`).get()?.cnt || 0);

    // Wipe candidates & runs, PRESERVE learned_patterns!
    db.exec("BEGIN");
    try {
      db.exec(`
        DELETE FROM solver_runs;
        DELETE FROM diagnostics;
        DELETE FROM interventions;
        DELETE FROM task_artifacts;
        DELETE FROM worker_jobs;
        DELETE FROM activity_logs;
        DELETE FROM tasks;
      `);
      db.prepare(
        `UPDATE batches SET status = 'RESET', stop_reason = ?, updated_at = ? WHERE IFNULL(status, '') IN ('RUNNING', 'PAUSED', 'RECOVERING', '')`,
      ).run(`Reset by operator — removed ${removed} candidate(s).`, now);
      if (batchId) {
        db.prepare(
          `UPDATE batches SET status = 'RESET', stop_reason = ?, updated_at = ? WHERE batch_id = ?`,
        ).run(`Reset by operator — removed ${removed} candidate(s). Board cleared.`, now, batchId);
      }
      db.exec("COMMIT");
    } catch (err) {
      try {
        db.exec("ROLLBACK");
      } catch {
        // ignore
      }
      throw err;
    }

    logActivity(`Operator reset: cleared ${removed} candidate(s); learned_patterns preserved.`, {
      batchId: batchId || undefined,
      level: "WARN",
    });

    this.current_batch_id = "";
    this.current_task_id = "";
    this.current_step = 0;
    this.last_error = "";
    this.current_action =
      removed > 0
        ? `Reset complete — removed ${removed} candidate(s). Learned patterns preserved.`
        : "Reset complete — board empty. Learned patterns preserved.";

    return {
      status: this.getStatus(),
      batch_id: batchId,
      removed,
      patterns_preserved: Number(db.prepare(`SELECT COUNT(*) AS cnt FROM learned_patterns`).get()?.cnt || 0),
      tasks_remaining: 0,
    };
  }

  private resolvePythonBin(): string {
    return resolvePythonBin();
  }

  private async runEngineBatch(batchId: string, resume: boolean): Promise<void> {
    const pythonBin = this.resolvePythonBin();
    const fileEnv = parseDotEnv();
    const childEnv: NodeJS.ProcessEnv = {
      ...process.env,
      ...fileEnv,
      FACTORY_DB_PATH: DB_PATH,
      FACTORY_ENV_PATH: ENV_PATH,
      FACTORY_SCRATCH_DIR: SCRATCH_ROOT,
      FACTORY_TASKS_DIR: TASKS_ROOT,
      FACTORY_EXPORTS_DIR: EXPORTS_ROOT,
      PYTHONUTF8: "1",
      PYTHONUNBUFFERED: "1",
    };
    const args = ["-m", "engine.orchestrator", "--batch-id", batchId];
    if (resume) args.push("--resume");

    await new Promise<void>((resolve, reject) => {
      const child = spawn(pythonBin, args, {
        cwd: REPO_ROOT,
        env: childEnv,
        stdio: ["ignore", "pipe", "pipe"],
      });
      this.pythonChild = child;
      let stderr = "";
      child.stdout?.on("data", (buf: Buffer) => {
        const lines = buf.toString("utf8").split(/\r?\n/).filter(Boolean);
        for (const line of lines) {
          this.current_action = line.slice(0, 220);
        }
      });
      child.stderr?.on("data", (buf: Buffer) => {
        stderr += buf.toString("utf8");
      });
      child.on("error", (err) => {
        this.pythonChild = null;
        reject(err);
      });
      child.on("close", (code) => {
        this.pythonChild = null;
        if (this.aborted) {
          resolve();
          return;
        }
        if (code === 0) resolve();
        else reject(new Error(stderr.trim().slice(-500) || `Engine exited with code ${code}`));
      });
    });
  }

  async start(body: Record<string, unknown>, opts: { singleTask?: boolean; resumeBatchId?: string } = {}) {
    const sBefore = readSettings();
    if (!sBefore.has_openai_api_key) {
      return {
        errorStatus: 400,
        detail: "Configure OPENAI_API_KEY / OPENAI_API_KEYS in Models & Env Settings before starting Autopilot.",
      };
    }

    const patch: Record<string, string> = {};
    for (const k of [
      "TARGET_DOMAIN",
      "GENERATE_CANDIDATES",
      "TARGET_BATCH_SIZE",
      "MAX_REVISIONS_PER_TASK",
      "CONCURRENT_DESIGN_WORKERS",
      "CONCURRENT_BUILDERS",
      "CALIBRATION_WORKERS",
      "PERFORMANCE_GRADERS",
      "MAX_RUNTIME_HOURS",
      "MAX_TOKEN_BUDGET",
      "MAX_COST_USD",
      "REPOSITORY_NAME",
      "MODEL_PROFILE",
      "CUSTOM_GRADE_CMD",
      "BUILD_TEAM_MODE",
      "MUTATION_KILL_FLOOR",
      "BLIND_PASS_THRESHOLD",
      "STALL_TIMEOUT_SEC",
      "LLM_TIMEOUT_SEC",
      "IDEA_TEMPLATE",
    ]) {
      if (body[k] !== undefined && body[k] !== null) {
        patch[k] = String(body[k]);
      }
    }
    for (const bk of ["AUTO_PACKAGE", "AUTO_ZIP", "AUTO_GIT_PUSH"]) {
      if (typeof body[bk] === "boolean") patch[bk] = body[bk] ? "true" : "false";
    }
    if (Object.keys(patch).length > 0) writeDotEnv(patch);

    const preflight = checkInfraPreflight();
    if (!preflight.ok) {
      return { errorStatus: 400, detail: preflight.detail };
    }
    if (this.active) {
      return { status: this.getStatus() };
    }

    const s = readSettings();
    const db = getDb();
    const now = utcNow();
    let batch: Record<string, unknown> | undefined;

    if (opts.resumeBatchId) {
      batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(opts.resumeBatchId);
      if (!batch) return { errorStatus: 404, detail: "Batch not found to resume." };
      db.prepare(`UPDATE batches SET status = 'RUNNING', stop_reason = '', updated_at = ? WHERE batch_id = ?`).run(
        now,
        opts.resumeBatchId,
      );
      batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(opts.resumeBatchId);
    } else {
      const batchId = `batch_${crypto.randomBytes(4).toString("hex")}`;
      const batchName =
        (typeof body.batch_name === "string" && body.batch_name.trim()) ||
        `Batch-${new Date().toISOString().slice(5, 16).replace(/[:T]/g, "")}`;
      db.prepare(
        `INSERT INTO batches (
          batch_id, batch_name, domain, generate_candidates, target_qualified,
          max_revisions, concurrent_design, concurrent_builders, calibration_workers,
          perf_graders, max_runtime_sec, max_token_budget, max_cost_usd,
          repository_name, model_profile, blind_models_csv, proxy_models_csv,
          auto_package, auto_zip, auto_git_push, custom_grade_cmd,
          tokens_used, prompt_tokens, completion_tokens, estimated_cost_usd,
          status, stop_reason, elapsed_sec, idea_template, started_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?, ?)`,
      ).run(
        batchId,
        batchName,
        s.TARGET_DOMAIN,
        opts.singleTask ? 1 : s.GENERATE_CANDIDATES,
        opts.singleTask ? 1 : s.TARGET_BATCH_SIZE,
        s.MAX_REVISIONS_PER_TASK,
        s.CONCURRENT_DESIGN_WORKERS,
        s.CONCURRENT_BUILDERS,
        s.CALIBRATION_WORKERS,
        s.PERFORMANCE_GRADERS,
        Math.round(s.MAX_RUNTIME_HOURS * 3600),
        s.MAX_TOKEN_BUDGET,
        s.MAX_COST_USD,
        s.REPOSITORY_NAME,
        s.MODEL_PROFILE,
        s.BLIND_SOLVER_MODELS,
        s.PROXY_MODELS,
        s.AUTO_PACKAGE ? 1 : 0,
        s.AUTO_ZIP ? 1 : 0,
        s.AUTO_GIT_PUSH ? 1 : 0,
        s.CUSTOM_GRADE_CMD,
        s.IDEA_TEMPLATE,
        now,
        now,
      );
      batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId);
    }

    if (!batch) return { errorStatus: 500, detail: "Failed to initialize batch record." };

    this.killOrphanFunnelProcesses();
    this.sweepStaleWorkerJobs(String(batch.batch_id), "start/resume sweep");

    this.aborted = false;
    this.active = true;
    this.continuous = !opts.singleTask;
    this.mode = opts.singleTask ? "SINGLE" : "FUNNEL_BATCH";
    this.current_batch_id = String(batch.batch_id);
    this.status_label = `RUNNING (${batch.batch_name})`;
    this.last_error = "";
    this.current_action = `Running ${batch.batch_name} (${batch.generate_candidates} candidates -> target ${batch.target_qualified})...`;

    void this.runContinuousLoop(batch, { singleTask: Boolean(opts.singleTask), resume: Boolean(opts.resumeBatchId) });
    return { status: this.getStatus() };
  }

  private async runContinuousLoop(
    initialBatch: Record<string, unknown>,
    opts: { singleTask: boolean; resume: boolean },
  ) {
    if (this.loopRunning) return;
    this.loopRunning = true;
    let batch = initialBatch;
    let resumeNext = opts.resume;
    try {
      while (!this.aborted) {
        const bid = String(batch.batch_id);
        this.active = true;
        this.current_batch_id = bid;
        this.status_label = `RUNNING (${batch.batch_name})`;
        try {
          await this.runEngineBatch(bid, resumeNext);
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          this.last_error = msg;
          getDb()
            .prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?`)
            .run(msg.slice(0, 500), utcNow(), bid);
          logActivity(`Funnel error: ${msg}`, { batchId: bid, level: "ERROR" });
          break;
        }
        if (opts.singleTask || this.aborted || !this.continuous) break;
        const fresh = getDb().prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(bid);
        const qualifiedCnt = Number(
          getDb().prepare(`SELECT COUNT(*) AS cnt FROM tasks WHERE batch_id = ? AND stage = 'QUALIFIED'`).get(bid)?.cnt || 0,
        );
        const targetCnt = Number(fresh?.target_qualified || 3);
        if (qualifiedCnt >= targetCnt) {
          break;
        }
        // Continuous mode: spawn follow-up batch if quota still unmet
        const nextId = `batch_${crypto.randomBytes(4).toString("hex")}`;
        const s = readSettings();
        const now = utcNow();
        const nextName = `Batch-${new Date().toISOString().slice(5, 16).replace(/[:T]/g, "")}`;
        getDb()
          .prepare(
            `INSERT INTO batches (
              batch_id, batch_name, domain, generate_candidates, target_qualified,
              max_revisions, concurrent_design, concurrent_builders, calibration_workers,
              perf_graders, max_runtime_sec, max_token_budget, max_cost_usd,
              repository_name, model_profile, blind_models_csv, proxy_models_csv,
              auto_package, auto_zip, auto_git_push, custom_grade_cmd,
              tokens_used, prompt_tokens, completion_tokens, estimated_cost_usd,
              status, stop_reason, elapsed_sec, idea_template, started_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?, ?)`,
          )
          .run(
            nextId,
            nextName,
            s.TARGET_DOMAIN,
            s.GENERATE_CANDIDATES,
            Math.max(1, targetCnt - qualifiedCnt),
            s.MAX_REVISIONS_PER_TASK,
            s.CONCURRENT_DESIGN_WORKERS,
            s.CONCURRENT_BUILDERS,
            s.CALIBRATION_WORKERS,
            s.PERFORMANCE_GRADERS,
            Math.round(s.MAX_RUNTIME_HOURS * 3600),
            s.MAX_TOKEN_BUDGET,
            s.MAX_COST_USD,
            s.REPOSITORY_NAME,
            s.MODEL_PROFILE,
            s.BLIND_SOLVER_MODELS,
            s.PROXY_MODELS,
            s.AUTO_PACKAGE ? 1 : 0,
            s.AUTO_ZIP ? 1 : 0,
            s.AUTO_GIT_PUSH ? 1 : 0,
            s.CUSTOM_GRADE_CMD,
            s.IDEA_TEMPLATE,
            now,
            now,
          );
        batch = getDb().prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(nextId) || batch;
        resumeNext = false;
      }
    } finally {
      this.loopRunning = false;
      this.active = false;
      this.mode = "IDLE";
      if (this.aborted) {
        this.status_label = "STOPPED";
      } else if (this.last_error) {
        this.status_label = "PAUSED";
      } else {
        this.status_label = "COMPLETED";
      }
    }
  }
}

function resolvePythonBin(): string {
  const candidates = [
    path.join(REPO_ROOT, ".venv", "Scripts", "python.exe"),
    path.join(REPO_ROOT, ".venv", "bin", "python"),
    process.platform === "win32" ? "python" : "python3",
  ];
  for (const p of candidates) {
    try {
      if (p === "python" || p === "python3") {
        execFileSync(process.platform === "win32" ? "where.exe" : "which", [p], { stdio: "ignore" });
        return p;
      }
      if (fs.existsSync(p)) return p;
    } catch {
      // try next
    }
  }
  throw new Error("Python 3.11+ runtime not found");
}

// Initialize DB & crash recovery on boot
getDb();
const controller = new NodeAutopilotController();

function buildStatusPayload(batchIdQuery = "") {
  const db = getDb();
  const settings = readSettings();
  const worker = controller.getStatus();
  const batch =
    (batchIdQuery && db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchIdQuery)) ||
    (worker.current_batch_id &&
      db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(worker.current_batch_id)) ||
    db.prepare(`SELECT * FROM batches ORDER BY started_at DESC, updated_at DESC LIMIT 1`).get() ||
    null;

  const activeBid = batch ? String(batch.batch_id) : "";
  const batchStatus = batch ? String(batch.status || "") : "";
  const tasks =
    !activeBid || batchStatus === "RESET"
      ? []
      : db
          .prepare(
            `SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason, a.useful_components_json, a.package_files_json
             FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id
             WHERE t.batch_id = ? ORDER BY t.ranking_score DESC, t.updated_at DESC LIMIT 300`,
          )
          .all(activeBid);

  const stageCounts: Record<string, number> = {
    WAITING: 0,
    DESIGNING: 0,
    SPARE: 0,
    BUILDING: 0,
    VERIFYING: 0,
    CALIBRATING: 0,
    HARDENING: 0,
    QUALIFIED: 0,
    RETIRED: 0,
  };
  for (const t of tasks) {
    const st = String(t.stage || "WAITING");
    if (st in stageCounts) stageCounts[st] += 1;
  }

  const activeTask =
    (worker.current_task_id && db.prepare(`SELECT * FROM tasks WHERE task_id = ?`).get(worker.current_task_id)) ||
    tasks[0] ||
    null;

  const batchOut = batch
    ? {
        ...batch,
        elapsed_sec: liveBatchElapsedSec(batch as Record<string, unknown>, Boolean(worker.active)),
      }
    : null;

  return {
    batch: batchOut,
    batches: db.prepare(`SELECT * FROM batches ORDER BY started_at DESC LIMIT 15`).all(),
    worker,
    preflight: checkInfraPreflight(),
    disk_usage_bytes: cachedDiskUsageBytes(),
    stats: {
      total_tasks: tasks.length,
      qualified_count: stageCounts.QUALIFIED,
      verified_hard: stageCounts.QUALIFIED,
      active_count:
        stageCounts.DESIGNING +
        stageCounts.BUILDING +
        stageCounts.VERIFYING +
        stageCounts.CALIBRATING +
        stageCounts.HARDENING,
      retired_count: stageCounts.RETIRED,
      waiting_count: stageCounts.WAITING,
      spare_count: stageCounts.SPARE,
      stage_counts: stageCounts,
      target_batch_size: batch ? Number(batch.target_qualified) : settings.TARGET_BATCH_SIZE,
    },
    settings,
    steps_catalog: STEPS_CATALOG,
    active_task: activeTask,
    activity_logs: db.prepare(`SELECT * FROM activity_logs ORDER BY log_id DESC LIMIT 150`).all().reverse(),
    tasks,
    diagnostics: db.prepare(`SELECT * FROM diagnostics ORDER BY created_at DESC LIMIT 80`).all(),
    interventions: db.prepare(`SELECT * FROM interventions ORDER BY created_at DESC LIMIT 60`).all(),
    learned_patterns: db
      .prepare(
        `SELECT * FROM learned_patterns ORDER BY COALESCE(weight_score, 1.0) DESC, success_count DESC, times_triggered DESC LIMIT 80`,
      )
      .all(),
    accepted_exemplars: db
      .prepare(`SELECT * FROM accepted_exemplars ORDER BY imported_at DESC LIMIT 80`)
      .all(),
  };
}

router.get("/preflight", (_req: Request, res: Response) => {
  res.json(checkInfraPreflight());
});

router.get("/status", (req: Request, res: Response) => {
  res.json(buildStatusPayload(String(req.query.batch_id || "")));
});

router.get("/state", (req: Request, res: Response) => {
  res.json(buildStatusPayload(String(req.query.batch_id || "")));
});

router.get("/settings", (_req: Request, res: Response) => {
  res.json(readSettings());
});

router.post("/settings", (req: Request, res: Response) => {
  const b = (req.body || {}) as Record<string, unknown>;
  const updates: Record<string, string> = {};
  for (const k of [
    "OPENAI_BASE_URL",
    "MODEL_PROFILE",
    "DESIGN_MODEL",
    "MAIN_MODEL",
    "TEST_AGENT_MODEL",
    "BLIND_SOLVER_MODELS",
    "PROXY_MODELS",
    "TARGET_DOMAIN",
    "GENERATE_CANDIDATES",
    "TARGET_BATCH_SIZE",
    "MAX_REVISIONS_PER_TASK",
    "CONCURRENT_DESIGN_WORKERS",
    "CONCURRENT_BUILDERS",
    "CALIBRATION_WORKERS",
    "PERFORMANCE_GRADERS",
    "MAX_RUNTIME_HOURS",
    "MAX_TOKEN_BUDGET",
    "MAX_COST_USD",
    "REPOSITORY_NAME",
    "CUSTOM_GRADE_CMD",
    "BUILD_TEAM_MODE",
    "MUTATION_KILL_FLOOR",
    "BLIND_PASS_THRESHOLD",
    "CRITIC_PASS_THRESHOLD",
    "STALL_TIMEOUT_SEC",
    "LLM_TIMEOUT_SEC",
    "IDEA_TEMPLATE",
  ]) {
    if (b[k] !== undefined && b[k] !== null) updates[k] = String(b[k]).trim();
  }
  for (const bk of ["AUTO_PACKAGE", "AUTO_ZIP", "AUTO_GIT_PUSH", "FACTORY_MOCK_LLM"]) {
    if (typeof b[bk] === "boolean") updates[bk] = b[bk] ? "true" : "false";
  }
  const rawKey = typeof b.OPENAI_API_KEY === "string" ? b.OPENAI_API_KEY.trim() : "";
  if (rawKey && !rawKey.includes("••••")) updates.OPENAI_API_KEY = rawKey;
  const rawKeys = typeof b.OPENAI_API_KEYS === "string" ? b.OPENAI_API_KEYS.trim() : "";
  if (rawKeys && !rawKeys.includes("••••")) {
    updates.OPENAI_API_KEYS = rawKeys;
    const first = rawKeys.split(/[\s,;]+/).map((s) => s.trim()).find(Boolean);
    if (first) updates.OPENAI_API_KEY = first;
  }
  writeDotEnv(updates);
  logActivity("Updated .env configuration from Control Room UI.");
  res.json({ saved: true, settings: readSettings() });
});

router.post("/autopilot/start", async (req: Request, res: Response) => {
  const result = await controller.start((req.body || {}) as Record<string, unknown>, { singleTask: false });
  if (result.errorStatus) {
    res.status(result.errorStatus).json({ detail: result.detail });
    return;
  }
  res.json(result.status);
});

router.post("/autopilot/run-one", async (req: Request, res: Response) => {
  const result = await controller.start((req.body || {}) as Record<string, unknown>, { singleTask: true });
  if (result.errorStatus) {
    res.status(result.errorStatus).json({ detail: result.detail });
    return;
  }
  res.json(result.status);
});

router.post("/autopilot/resume", async (req: Request, res: Response) => {
  const db = getDb();
  const qBid = String(req.query.batch_id || "").trim();
  const latest = qBid
    ? db.prepare(`SELECT batch_id, status FROM batches WHERE batch_id = ?`).get(qBid)
    : db
        .prepare(
          `SELECT batch_id, status FROM batches WHERE IFNULL(status, '') NOT IN ('RESET', 'COMPLETED') ORDER BY started_at DESC LIMIT 1`,
        )
        .get();
  if (!latest) {
    res.status(404).json({ detail: "No batch exists to resume. Use Start for a fresh batch." });
    return;
  }
  if (String(latest.status || "") === "RESET") {
    res.status(409).json({ detail: "That batch was reset. Use Start for a fresh batch." });
    return;
  }
  const result = await controller.start({}, { resumeBatchId: String(latest.batch_id) });
  if (result.errorStatus) {
    res.status(result.errorStatus).json({ detail: result.detail });
    return;
  }
  res.json(result.status);
});

router.post("/autopilot/stop", (_req: Request, res: Response) => {
  res.json(controller.stop());
});

router.post("/autopilot/pause", (_req: Request, res: Response) => {
  res.json(controller.stop());
});

router.post("/autopilot/reset", (_req: Request, res: Response) => {
  res.json(controller.reset());
});

router.get("/candidates/:taskId", (req: Request, res: Response) => {
  const taskId = String(req.params.taskId || "");
  if (!/^[A-Za-z0-9._-]+$/.test(taskId)) {
    res.status(400).json({ detail: "Invalid task_id" });
    return;
  }
  const db = getDb();
  const task = db
    .prepare(
      `SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason, a.audit_report_json, a.useful_components_json, a.package_files_json
       FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id WHERE t.task_id = ?`,
    )
    .get(taskId);
  if (!task) {
    res.status(404).json({ detail: "Candidate not found" });
    return;
  }
  const version = Number(task.version || 1);
  const runs = db.prepare(`SELECT * FROM solver_runs WHERE task_id = ? ORDER BY created_at DESC LIMIT 120`).all(taskId);
  const safeJson = (val: unknown, fb: unknown) => {
    try {
      return typeof val === "string" && val ? JSON.parse(val) : fb;
    } catch {
      return fb;
    }
  };
  const blindBoard = Array.from({ length: 5 }, (_, i) => {
    const slot = `blind-${i + 1}`;
    const found = runs.find((r) => Number(r.version) === version && r.slot === slot);
    return (
      found || {
        slot,
        model_name: "Pending",
        run_status: "PENDING",
        reward: null,
        checks_passed: 0,
        checks_failed: 0,
        failure_family: "",
        patch_lines: 0,
      }
    );
  });

  res.json({
    task,
    steps_catalog: STEPS_CATALOG,
    worker_tree: db.prepare(`SELECT * FROM worker_jobs WHERE task_id = ? ORDER BY started_at DESC LIMIT 50`).all(taskId),
    console_logs: db.prepare(`SELECT * FROM activity_logs WHERE task_id = ? ORDER BY log_id DESC LIMIT 120`).all(taskId).reverse(),
    oracle_run: runs.find((r) => Number(r.version) === version && r.slot === "oracle") || null,
    nop_run: runs.find((r) => Number(r.version) === version && r.slot === "nop") || null,
    oracle_runs: safeJson(task.oracle_runs_json, []),
    nop_runs: safeJson(task.nop_runs_json, []),
    blind_scoreboard: blindBoard,
    critic_runs: runs.filter((r) => Number(r.version) === version && String(r.slot).startsWith("critic-")),
    proxy_results: safeJson(task.proxy_results_json, []),
    mutation_results: safeJson(task.mutation_results_json, []),
    hardening_history: safeJson(task.hardening_history_json, []),
    frozen_hashes: safeJson(task.frozen_hashes_json, {}),
    ranking_breakdown: safeJson(task.ranking_breakdown_json, {}),
    retirement_dossier: safeJson(task.retirement_json, {}),
    step_timings_ms: safeJson(task.step_timings_json, {}),
    fixture_results: safeJson(task.fixture_results_json, {}),
    auditor_results: safeJson(task.auditor_results_json, {}),
    qc_evidence: safeJson(task.qc_evidence_json, {}),
    package_files: safeJson(task.package_files_json, []),
    audit_report: safeJson(task.audit_report_json, {}),
    runs,
    diagnostics: db.prepare(`SELECT * FROM diagnostics WHERE task_id = ? ORDER BY created_at DESC LIMIT 60`).all(taskId),
    interventions: db.prepare(`SELECT * FROM interventions WHERE task_id = ? ORDER BY created_at DESC LIMIT 40`).all(taskId),
  });
});

router.get("/candidates/:taskId/file", (req: Request, res: Response) => {
  const taskId = String(req.params.taskId || "");
  const relPath = String(req.query.path || "");
  if (!/^[A-Za-z0-9._-]+$/.test(taskId) || !relPath) {
    res.status(400).json({ detail: "Invalid task_id or path" });
    return;
  }
  const db = getDb();
  const row = db
    .prepare(
      `SELECT t.task_name, a.package_dir FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id WHERE t.task_id = ?`,
    )
    .get(taskId);
  if (!row) {
    res.status(404).json({ detail: "Candidate not found" });
    return;
  }
  const pkgDir = fs.existsSync(path.join(TASKS_ROOT, String(row.task_name)))
    ? path.join(TASKS_ROOT, String(row.task_name))
    : String(row.package_dir || "");
  if (!pkgDir || !fs.existsSync(pkgDir)) {
    res.status(404).json({ detail: "Package directory not available on disk" });
    return;
  }
  const baseDir = path.resolve(pkgDir);
  const resolved = path.resolve(baseDir, relPath);
  if (
    !resolved.startsWith(baseDir + path.sep) ||
    !fs.existsSync(resolved) ||
    !fs.statSync(resolved).isFile()
  ) {
    res.status(403).json({ detail: "Invalid or missing file path" });
    return;
  }
  res.json({ path: relPath, content: fs.readFileSync(resolved, "utf8").slice(0, 120_000) });
});

router.get("/export", (_req: Request, res: Response) => {
  const bundle = path.join(EXPORTS_ROOT, "qualified-batch-bundle.zip");
  if (fs.existsSync(bundle)) {
    res.download(bundle);
    return;
  }
  res.status(404).json({ detail: "No qualified tasks bundle exported yet." });
});

function syncLocalExemplars(): { imported_count?: number; skipped?: string[] } {
  if (!fs.existsSync(EXEMPLARS_ROOT)) return { imported_count: 0, skipped: [] };
  const pythonBin = resolvePythonBin();
  const out = execFileSync(pythonBin, ["-m", "engine.exemplars", "--sync-local", "--source", "reference-sample"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      FACTORY_DB_PATH: DB_PATH,
      FACTORY_ENV_PATH: ENV_PATH,
      FACTORY_EXEMPLARS_DIR: EXEMPLARS_ROOT,
      PYTHONUTF8: "1",
    },
    encoding: "utf8",
    timeout: 30_000,
  });
  return JSON.parse(out.trim().split(/\r?\n/).pop() || "{}") as {
    imported_count?: number;
    skipped?: string[];
  };
}

try {
  const db = getDb();
  const cnt = Number(db.prepare(`SELECT COUNT(*) AS cnt FROM accepted_exemplars`).get()?.cnt || 0);
  if (cnt === 0 && fs.existsSync(EXEMPLARS_ROOT) && fs.readdirSync(EXEMPLARS_ROOT).length > 0) {
    syncLocalExemplars();
  }
} catch {
  // best-effort boot sync of local reference samples
}

router.get("/exemplars", (_req: Request, res: Response) => {
  const db = getDb();
  const rows = db.prepare(`SELECT * FROM accepted_exemplars ORDER BY imported_at DESC LIMIT 80`).all();
  res.json({ exemplars: rows });
});

router.post("/exemplars/sync", (_req: Request, res: Response) => {
  try {
    const parsed = syncLocalExemplars();
    logActivity(`Synced ${parsed.imported_count ?? 0} local reference task sample(s) from exemplars/.`, {
      level: "SUCCESS",
    });
    res.json(parsed);
  } catch (err) {
    res.status(500).json({
      detail: err instanceof Error ? err.message : "Failed to sync local reference samples",
    });
  }
});

router.delete("/exemplars/:exemplarId", (req: Request, res: Response) => {
  const exemplarId = String(req.params.exemplarId || "");
  if (!/^[A-Za-z0-9._-]+$/.test(exemplarId)) {
    res.status(400).json({ detail: "Invalid exemplar_id" });
    return;
  }
  const db = getDb();
  const row = db
    .prepare(`SELECT exemplar_id, task_name, local_dir FROM accepted_exemplars WHERE exemplar_id = ?`)
    .get(exemplarId);
  if (!row) {
    res.status(404).json({ detail: "Exemplar not found" });
    return;
  }
  db.prepare(`DELETE FROM accepted_exemplars WHERE exemplar_id = ?`).run(exemplarId);
  const localDir = path.resolve(String(row.local_dir || ""));
  if (localDir.startsWith(EXEMPLARS_ROOT + path.sep) && fs.existsSync(localDir)) {
    fs.rmSync(localDir, { recursive: true, force: true });
  }
  logActivity(`Removed reference sample ${row.task_name} from local exemplar library.`, { level: "WARN" });
  res.json({ deleted: true, exemplar_id: exemplarId });
});

router.get("/exemplars/:exemplarId/file", (req: Request, res: Response) => {
  const exemplarId = String(req.params.exemplarId || "");
  const relPath = String(req.query.path || "");
  if (!/^[A-Za-z0-9._-]+$/.test(exemplarId) || !relPath) {
    res.status(400).json({ detail: "Invalid exemplar_id or path" });
    return;
  }
  const db = getDb();
  const row = db
    .prepare(`SELECT local_dir FROM accepted_exemplars WHERE exemplar_id = ?`)
    .get(exemplarId);
  if (!row || !row.local_dir) {
    res.status(404).json({ detail: "Exemplar not found" });
    return;
  }
  const baseDir = path.resolve(String(row.local_dir));
  const resolved = path.resolve(baseDir, relPath);
  if (
    !baseDir.startsWith(EXEMPLARS_ROOT + path.sep) ||
    !resolved.startsWith(baseDir + path.sep) ||
    !fs.existsSync(resolved) ||
    !fs.statSync(resolved).isFile()
  ) {
    res.status(403).json({ detail: "Invalid or missing exemplar file path" });
    return;
  }
  res.json({ path: relPath, content: fs.readFileSync(resolved, "utf8").slice(0, 120_000) });
});

export default router;
