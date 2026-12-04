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

const STEPS_CATALOG = [
  { step: 1, stage: "DESIGNING", label: "Generate several concepts" },
  { step: 2, stage: "DESIGNING", label: "Review and rank concepts" },
  { step: 3, stage: "DESIGNING", label: "Select the strongest" },
  { step: 4, stage: "BUILDING", label: "Write public specification" },
  { step: 5, stage: "BUILDING", label: "Build optimized reference" },
  { step: 6, stage: "BUILDING", label: "Derive substantial defective starter" },
  { step: 7, stage: "BUILDING", label: "Independently build verifier" },
  { step: 8, stage: "BUILDING", label: "Build analytical stress cases" },
  { step: 9, stage: "VERIFYING", label: "Build mutation suite" },
  { step: 10, stage: "VERIFYING", label: "Integrate schema" },
  { step: 11, stage: "VERIFYING", label: "Run Oracle" },
  { step: 12, stage: "VERIFYING", label: "Run NOP" },
  { step: 13, stage: "VERIFYING", label: "Run package checks" },
  { step: 14, stage: "VERIFYING", label: "Freeze hashes" },
  { step: 15, stage: "CALIBRATING", label: "Run five isolated blind solvers" },
  { step: 16, stage: "CALIBRATING", label: "Run solver-critic-fixer teams" },
  { step: 17, stage: "CALIBRATING", label: "Review genuine failures" },
  { step: 18, stage: "HARDENING", label: "Structurally harden or qualify" },
  { step: 19, stage: "QUALIFIED", label: "Package and audit" },
  { step: 20, stage: "QUALIFIED", label: "Commit, archive, and report" },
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
    PRAGMA foreign_keys=ON;

    CREATE TABLE IF NOT EXISTS batches (
      batch_id TEXT PRIMARY KEY,
      batch_name TEXT NOT NULL,
      domain TEXT NOT NULL DEFAULT 'Mixed',
      generate_candidates INTEGER NOT NULL DEFAULT 20,
      target_qualified INTEGER NOT NULL DEFAULT 3,
      max_revisions INTEGER NOT NULL DEFAULT 10,
      concurrent_design INTEGER NOT NULL DEFAULT 4,
      concurrent_builders INTEGER NOT NULL DEFAULT 2,
      calibration_workers INTEGER NOT NULL DEFAULT 3,
      perf_graders INTEGER NOT NULL DEFAULT 1,
      max_runtime_sec INTEGER NOT NULL DEFAULT 86400,
      max_token_budget INTEGER NOT NULL DEFAULT 5000000,
      max_cost_usd REAL NOT NULL DEFAULT 50.0,
      repository_name TEXT NOT NULL DEFAULT 'harbor-tasks',
      model_profile TEXT NOT NULL DEFAULT 'gpt-4o-frontier',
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
      max_revisions INTEGER NOT NULL DEFAULT 10,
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
  `);

  // Safe upgrades for DBs created before outcome-weighted memory columns existed.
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
  const target = fs.existsSync(ENV_PATH)
    ? ENV_PATH
    : path.join(REPO_ROOT, ".env.example");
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

function apiKeyPoolSize(): number {
  return Math.max(1, listApiKeys().length);
}

function apiKeyForSlot(slot: number): string {
  const keys = listApiKeys();
  if (!keys.length) return "";
  return keys[(Math.max(1, slot) - 1) % keys.length];
}

function maskSecret(val: string): string {
  const c = val.trim();
  if (!c) return "";
  if (c.length <= 8) return "••••••••";
  return `${c.slice(0, 4)}••••${c.slice(-4)}`;
}

function readSettings() {
  const keys = listApiKeys();
  const keyCap = Math.max(1, Math.min(8, keys.length || 1));
  const apiKey = keys[0] || "";
  return {
    OPENAI_BASE_URL: envStr("OPENAI_BASE_URL", "https://token.sensenova.ai/v1"),
    has_openai_api_key: Boolean(apiKey),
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
    GENERATE_CANDIDATES: Math.max(1, envInt("GENERATE_CANDIDATES", 20)),
    TARGET_BATCH_SIZE: Math.max(1, envInt("TARGET_BATCH_SIZE", 3)),
    MAX_REVISIONS_PER_TASK: Math.max(1, envInt("MAX_REVISIONS_PER_TASK", 10)),
    // Cap concurrency to key-pool size so each worker can own a distinct quota.
    CONCURRENT_DESIGN_WORKERS: Math.max(1, Math.min(keyCap, envInt("CONCURRENT_DESIGN_WORKERS", keyCap))),
    CONCURRENT_BUILDERS: Math.max(1, Math.min(keyCap, envInt("CONCURRENT_BUILDERS", keyCap))),
    CALIBRATION_WORKERS: Math.max(1, Math.min(keyCap, envInt("CALIBRATION_WORKERS", keyCap))),
    PERFORMANCE_GRADERS: Math.max(1, envInt("PERFORMANCE_GRADERS", 1)),
    MAX_RUNTIME_HOURS: Math.max(0.1, envFloat("MAX_RUNTIME_HOURS", 24)),
    MAX_TOKEN_BUDGET: Math.max(10000, envInt("MAX_TOKEN_BUDGET", 5000000)),
    MAX_COST_USD: Math.max(0.5, envFloat("MAX_COST_USD", 50.0)),
    REPOSITORY_NAME: envStr("REPOSITORY_NAME", "harbor-tasks"),
    AUTO_PACKAGE: envBool("AUTO_PACKAGE", true),
    AUTO_ZIP: envBool("AUTO_ZIP", true),
    AUTO_GIT_PUSH: envBool("AUTO_GIT_PUSH", false),
    CUSTOM_GRADE_CMD: envStr("CUSTOM_GRADE_CMD", ""),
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
      if (ent.isDirectory()) {
        stack.push(full);
      } else if (ent.isFile()) {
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
  // Full scratch/tasks walks are expensive — don't block every status poll.
  if (now - _diskCacheAt < 20_000 && _diskCacheBytes >= 0) {
    return _diskCacheBytes;
  }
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
  if (!workerActive || status !== "RUNNING") {
    return stored;
  }
  const updatedMs = Date.parse(String(batch.updated_at || ""));
  if (!Number.isFinite(updatedMs)) return stored;
  // Drift from last DB write so Runtime keeps moving between funnel checkpoints.
  return Math.max(0, Math.round((stored + Math.max(0, (Date.now() - updatedMs) / 1000)) * 10) / 10);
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
  private pythonFunnelLock = false;

  private killPythonFunnel(reason = "stopped") {
    const child = this.pythonChild;
    this.pythonChild = null;
    if (!child || child.killed) return;
    try {
      child.kill("SIGTERM");
    } catch {
      // ignore
    }
    // Windows fallback: force-kill if still alive shortly after.
    setTimeout(() => {
      try {
        if (!child.killed) child.kill("SIGKILL");
      } catch {
        // ignore
      }
    }, 1500);
    logActivity(`Python funnel ${reason}.`, { level: "WARN" });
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

  /** Close RUNNING/QUEUED worker rows so the UI cannot show ghost builders after pause/resume. */
  private sweepStaleWorkerJobs(batchId = "", reason = "operator pause") {
    const db = getDb();
    const now = utcNow();
    const suffix = ` [${reason}]`;
    if (batchId) {
      db.prepare(
        `UPDATE worker_jobs
         SET status = 'INTERRUPTED',
             finished_at = ?,
             detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ?, 1, 400) END
         WHERE batch_id = ? AND status IN ('RUNNING', 'QUEUED')`,
      ).run(now, `%${reason}%`, suffix, batchId);
    } else {
      db.prepare(
        `UPDATE worker_jobs
         SET status = 'INTERRUPTED',
             finished_at = ?,
             detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ?, 1, 400) END
         WHERE status IN ('RUNNING', 'QUEUED')`,
      ).run(now, `%${reason}%`, suffix);
    }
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
    // Critical: actually stop the Python funnel (pause used to leave it running = "frozen").
    this.killPythonFunnel("killed by operator pause");
    this.killOrphanFunnelProcesses();
    this.pythonFunnelLock = false;
    this.sweepStaleWorkerJobs(batchId, "operator pause");
    if (batchId) {
      getDb()
        .prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?`)
        .run("Paused by operator", utcNow(), batchId);
      if (wasActive) {
        logActivity("Autopilot paused by operator.", {
          batchId,
          level: "WARN",
        });
      }
    }
    this.current_task_id = "";
    return this.getStatus();
  }

  /** Stop funnel and hard-delete every candidate so the ALL board is empty. */
  reset() {
    this.aborted = true;
    this.active = false;
    this.continuous = false;
    this.loopRunning = false;
    this.mode = "IDLE";
    this.status_label = "IDLE";
    this.killPythonFunnel("killed by operator reset");
    this.killOrphanFunnelProcesses();
    this.pythonFunnelLock = false;

    const db = getDb();
    const now = utcNow();
    const latest =
      (this.current_batch_id &&
        db.prepare(`SELECT batch_id FROM batches WHERE batch_id = ?`).get(this.current_batch_id)) ||
      db.prepare(`SELECT batch_id FROM batches ORDER BY started_at DESC, updated_at DESC LIMIT 1`).get();
    const batchId = latest ? String(latest.batch_id) : "";

    // Wipe ALL candidates across every batch — ALL filter must go empty.
    const removed = Number(db.prepare(`SELECT COUNT(*) AS cnt FROM tasks`).get()?.cnt || 0);
    // node:sqlite DatabaseSync has no .transaction(); use a manual BEGIN/COMMIT.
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

    logActivity(`Operator reset: wiped ${removed} candidate(s); board cleared.`, {
      batchId: batchId || undefined,
      level: "WARN",
    });

    this.current_batch_id = "";
    this.current_task_id = "";
    this.current_step = 0;
    this.last_error = "";
    this.current_action =
      removed > 0
        ? `Reset complete — removed ${removed} candidate(s). Board empty. Click Start for a fresh batch.`
        : "Reset complete — board already empty. Click Start for a fresh batch.";

    return {
      status: this.getStatus(),
      batch_id: batchId,
      removed,
      kept_qualified: 0,
      tasks_remaining: Number(db.prepare(`SELECT COUNT(*) AS cnt FROM tasks`).get()?.cnt || 0),
    };
  }

  async start(body: Record<string, unknown>, opts: { singleTask?: boolean; resumeBatchId?: string } = {}) {
    const apiKey = listApiKeys()[0] || "";
    if (!apiKey) {
      return {
        errorStatus: 400,
        detail: "Configure OPENAI_API_KEY or OPENAI_API_KEYS in Models & Env Settings before starting Autopilot.",
      };
    }
    if (this.active) {
      return { status: this.getStatus() };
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
    ]) {
      if (body[k] !== undefined && body[k] !== null) {
        patch[k] = String(body[k]);
      }
    }
    for (const bk of ["AUTO_PACKAGE", "AUTO_ZIP", "AUTO_GIT_PUSH"]) {
      if (typeof body[bk] === "boolean") {
        patch[bk] = body[bk] ? "true" : "false";
      }
    }
    if (Object.keys(patch).length > 0) {
      writeDotEnv(patch);
    }

    const s = readSettings();
    const db = getDb();
    const now = utcNow();
    let batch: Record<string, unknown> | undefined;

    if (opts.resumeBatchId) {
      batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(opts.resumeBatchId);
      if (!batch) {
        return { errorStatus: 404, detail: "Batch not found to resume." };
      }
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
          status, stop_reason, elapsed_sec, started_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?)`,
      ).run(
        batchId,
        batchName,
        s.TARGET_DOMAIN,
        opts.singleTask ? 1 : s.GENERATE_CANDIDATES,
        opts.singleTask ? 1 : s.TARGET_BATCH_SIZE,
        s.MAX_REVISIONS_PER_TASK,
        // Keep full key utilization even on single-task — factory stations stay hot.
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
        now,
        now,
      );
      batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId);
    }

    if (!batch) {
      return { errorStatus: 500, detail: "Failed to initialize batch record." };
    }

    // If a previous pause left ghost jobs, clear them before the new loop starts.
    this.killOrphanFunnelProcesses();
    this.sweepStaleWorkerJobs(String(batch.batch_id), "start/resume sweep");

    this.aborted = false;
    this.active = true;
    this.continuous = !opts.singleTask;
    this.mode = opts.singleTask ? "SINGLE" : "FUNNEL_BATCH";
    this.current_batch_id = String(batch.batch_id);
    this.status_label = `RUNNING (${batch.batch_name})`;
    this.current_step = 1;
    this.last_error = "";
    this.current_action = `Running batch ${batch.batch_name} (${batch.generate_candidates} candidates -> target ${batch.target_qualified} qualified)...`;

    void this.runContinuousAutopilot(batch, { singleTask: Boolean(opts.singleTask) });
    return { status: this.getStatus() };
  }

  private createBatchFromSettings(body: Record<string, unknown> = {}): Record<string, unknown> {
    const s = readSettings();
    const db = getDb();
    const now = utcNow();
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
        status, stop_reason, elapsed_sec, started_at, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?)`,
    ).run(
      batchId,
      batchName,
      s.TARGET_DOMAIN,
      s.GENERATE_CANDIDATES,
      s.TARGET_BATCH_SIZE,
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
      now,
      now,
    );
    const batch = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId);
    if (!batch) {
      throw new Error("Failed to create continuous-batch record");
    }
    return batch;
  }

  private async runContinuousAutopilot(
    initialBatch: Record<string, unknown>,
    opts: { singleTask?: boolean } = {},
  ) {
    if (this.loopRunning) return;
    this.loopRunning = true;
    let batch = initialBatch;
    let consecutiveFailures = 0;

    try {
      while (!this.aborted) {
        this.active = true;
        this.mode = opts.singleTask ? "SINGLE" : "FUNNEL_BATCH";
        this.current_batch_id = String(batch.batch_id);
        this.status_label = `RUNNING (${batch.batch_name})`;
        this.current_step = 1;
        this.current_action = `Autonomous run: ${batch.batch_name} (${batch.generate_candidates} -> ${batch.target_qualified})`;
        logActivity(`Continuous autopilot engaged for ${batch.batch_name}`, {
          batchId: String(batch.batch_id),
          level: "INFO",
        });

        try {
          await this.executeBatch(batch);
          consecutiveFailures = 0;
          this.last_error = "";
        } catch (err) {
          consecutiveFailures += 1;
          const msg = err instanceof Error ? err.message : String(err);
          this.last_error = msg;
          const batchId = String(batch.batch_id);
          getDb()
            .prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?`)
            .run(`Auto-retry pending: ${msg}`.slice(0, 500), utcNow(), batchId);
          logActivity(`Funnel failure #${consecutiveFailures}: ${msg}`, {
            batchId,
            step: 4,
            level: "ERROR",
          });

          if (this.aborted) break;

          // Resume the same batch a few times before rolling to a fresh batch.
          const backoffMs = Math.min(120_000, 5_000 * 2 ** Math.min(consecutiveFailures - 1, 4));
          this.current_action = `Recovering in ${Math.round(backoffMs / 1000)}s (failure ${consecutiveFailures})...`;
          this.status_label = "RECOVERING";
          await this.sleep(backoffMs);

          if (this.aborted) break;

          if (consecutiveFailures < 5) {
            getDb()
              .prepare(`UPDATE batches SET status = 'RUNNING', stop_reason = '', updated_at = ? WHERE batch_id = ?`)
              .run(utcNow(), batchId);
            batch = getDb().prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId) || batch;
            continue;
          }

          logActivity("Too many consecutive failures — starting a fresh continuous batch", {
            batchId,
            level: "WARN",
          });
          consecutiveFailures = 0;
          if (opts.singleTask) break;
          batch = this.createBatchFromSettings();
          continue;
        }

        if (opts.singleTask || this.aborted || !this.continuous) break;

        // Batch finished (qualified or not) — keep mining with a new batch.
        const finishedId = String(batch.batch_id);
        const fresh = getDb().prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(finishedId);
        logActivity(
          `Batch complete (${fresh?.status || "DONE"}). Spawning next autonomous batch...`,
          { batchId: finishedId, level: "SUCCESS" },
        );
        this.current_action = "Starting next autonomous batch...";
        await this.sleep(2500);
        if (this.aborted) break;
        batch = this.createBatchFromSettings();
      }
    } finally {
      this.loopRunning = false;
      this.active = false;
      this.mode = "IDLE";
      if (this.aborted) {
        this.status_label = "STOPPED";
        this.current_action = "Paused by operator — batch state preserved in SQLite WAL.";
      } else if (opts.singleTask) {
        this.status_label = "COMPLETED";
        this.current_action = "Single-task run finished.";
      } else {
        this.status_label = "IDLE";
        this.current_action = this.last_error
          ? `Autopilot idle after error: ${this.last_error}`
          : "Autopilot idle.";
      }
    }
  }

  private sleep(ms: number) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  private commandExists(bin: string): boolean {
    try {
      if (process.platform === "win32") {
        execFileSync("where.exe", [bin], { stdio: "ignore" });
      } else {
        execFileSync("which", [bin], { stdio: "ignore" });
      }
      return true;
    } catch {
      return false;
    }
  }

  private parseModelJson(raw: string): Record<string, unknown> {
    let cleaned = raw.trim().replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/i, "");
    const firstBrace = cleaned.indexOf("{");
    const lastBrace = cleaned.lastIndexOf("}");
    if (firstBrace >= 0 && lastBrace > firstBrace) {
      cleaned = cleaned.slice(firstBrace, lastBrace + 1);
    }
    cleaned = cleaned
      .replace(/,\s*([}\]])/g, "$1")
      .replace(/[\u0000-\u0019]+/g, " ")
      .replace(/\n/g, " ");
    try {
      return JSON.parse(cleaned) as Record<string, unknown>;
    } catch {
      // Truncate to last complete object-ish fragment and retry once more.
      const repaired = cleaned.replace(/,\s*$/, "").replace(/("[^"]*")\s*:[^,}\]]*$/, "$1: null");
      return JSON.parse(repaired) as Record<string, unknown>;
    }
  }

  private async callLlmDesign(
    batchId: string,
    taskId: string,
    domain: string,
    workerSlot = 1,
  ): Promise<{
    task_name: string;
    domain: string;
    concept_summary: string;
    design_novelty: number;
    difficulty_clusters: string[];
    concepts_considered: Array<Record<string, unknown>>;
    tokens: number;
    cost: number;
  }> {
    const baseUrl = envStr("OPENAI_BASE_URL", "https://token.sensenova.ai/v1").replace(/\/+$/, "");
    const keys = listApiKeys();
    const model = envStr("DESIGN_MODEL", "sensenova-6.8-flash");
    const maxAttempts = 5;
    let lastError: Error | null = null;
    let totalPrompt = 0;
    let totalComp = 0;
    let keyIdx = (Math.max(1, workerSlot) - 1) % Math.max(1, keys.length);

    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        const apiKey = keys[keyIdx % keys.length] || "";
        if (!apiKey) throw new Error("No API keys configured in OPENAI_API_KEYS / OPENAI_API_KEY");
        const resp = await fetch(`${baseUrl}/chat/completions`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${apiKey}`,
          },
          body: JSON.stringify({
            model,
            temperature: attempt === 1 ? 0.4 : 0.2,
            messages: [
              {
                role: "system",
                content:
                  "You are a Benchmark Concept Architect & Reviewer. Propose 3 distinct Python engineering benchmark task concepts " +
                  "with exact arithmetic, branching rollback, non-recursive execution (<256 MiB), and <100 changed-line repair target, " +
                  "then select the strongest. Return ONLY compact valid JSON (no markdown): " +
                  "{\"selected\": {\"task_name\": \"slug\", \"domain\": \"...\", \"concept_summary\": \"...\", " +
                  "\"design_novelty\": 0.85, \"difficulty_clusters\": [\"a\", \"b\", \"c\", \"d\"]}, \"ranked\": []}",
              },
              {
                role: "user",
                content:
                  `Target Domain: ${domain}. Generate 3 concepts and select the hardest. ` +
                  (attempt > 1
                    ? "Previous response was invalid JSON or rate-limited — reply with a shorter valid JSON object only."
                    : ""),
              },
            ],
          }),
        });

        if (!resp.ok) {
          const text = await resp.text();
          if (resp.status === 429 || /rpm exhausted|quota_exceeded/i.test(text)) {
            // Rotate to next key (separate quota) before backing off.
            keyIdx = (keyIdx + 1) % Math.max(1, keys.length);
            const waitMs =
              keys.length > 1
                ? Math.min(8_000, 800 * attempt)
                : Math.min(60_000, 2_000 * 2 ** (attempt - 1));
            logActivity(
              `Design rate-limited on key#${keyIdx || keys.length} (attempt ${attempt}/${maxAttempts}), rotating + wait ${waitMs}ms`,
              {
                batchId,
                taskId,
                level: "WARN",
              },
            );
            await this.sleep(waitMs);
            lastError = new Error(`LLM API error (${resp.status}): ${text.slice(0, 200)}`);
            continue;
          }
          if (resp.status === 400 && /Inappropriate|security/i.test(text) && attempt < maxAttempts) {
            await this.sleep(1000 * attempt);
            lastError = new Error(`LLM API error (${resp.status}): ${text.slice(0, 200)}`);
            continue;
          }
          throw new Error(`LLM API error (${resp.status}): ${text.slice(0, 200)}`);
        }

        const jsonResp = (await resp.json()) as {
          choices?: Array<{ message?: { content?: string } }>;
          usage?: { prompt_tokens?: number; completion_tokens?: number };
        };
        const promptT = Number(jsonResp.usage?.prompt_tokens || 0);
        const compT = Number(jsonResp.usage?.completion_tokens || 0);
        totalPrompt += promptT;
        totalComp += compT;

        const raw = (jsonResp.choices?.[0]?.message?.content || "{}").trim();
        let parsed: Record<string, unknown>;
        try {
          parsed = this.parseModelJson(raw);
        } catch (parseErr) {
          lastError = parseErr instanceof Error ? parseErr : new Error(String(parseErr));
          await this.sleep(800 * attempt);
          continue;
        }

        const totalT = totalPrompt + totalComp;
        const cost = Number(((totalPrompt * 2.5 + totalComp * 10.0) / 1_000_000).toFixed(6));
        const db = getDb();
        db.prepare(
          `UPDATE batches SET tokens_used = tokens_used + ?, prompt_tokens = prompt_tokens + ?, completion_tokens = completion_tokens + ?, estimated_cost_usd = ROUND(estimated_cost_usd + ?, 6), updated_at = ? WHERE batch_id = ?`,
        ).run(totalT, totalPrompt, totalComp, cost, utcNow(), batchId);

        const sel = (parsed.selected || parsed) as Record<string, unknown>;
        const slugBase = String(sel.task_name || `task-${taskId.slice(-6)}`)
          .toLowerCase()
          .replace(/[^a-z0-9_-]+/g, "-")
          .replace(/^-+|-+$/g, "")
          .slice(0, 40);
        return {
          task_name: `${slugBase || "benchmark-engine"}-${taskId.slice(-4)}`,
          domain: String(sel.domain || (domain === "Mixed" ? "Systems" : domain)),
          concept_summary: String(sel.concept_summary || ""),
          design_novelty: Math.max(0.1, Math.min(1.0, Number(sel.design_novelty || 0.82))),
          difficulty_clusters: Array.isArray(sel.difficulty_clusters)
            ? sel.difficulty_clusters.map(String)
            : [
                "Exact rational serialization",
                "Atomic branching rollback",
                "Sparse state normalization",
                "Non-recursive 256 MiB memory efficiency",
              ],
          concepts_considered: Array.isArray(parsed.ranked)
            ? (parsed.ranked as Array<Record<string, unknown>>)
            : [],
          tokens: totalT,
          cost,
        };
      } catch (err) {
        lastError = err instanceof Error ? err : new Error(String(err));
        if (attempt < maxAttempts) {
          await this.sleep(1000 * attempt);
          continue;
        }
      }
    }

    throw lastError || new Error("LLM design failed after retries");
  }

  private killOrphanFunnelProcesses() {
    // Windows can leave orphaned `python -c BatchFunnelEngine` processes after pause/retry.
    try {
      if (process.platform === "win32") {
        execFileSync(
          "powershell.exe",
          [
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | " +
              "Where-Object { $_.CommandLine -match 'BatchFunnelEngine|run_funnel_batch' } | " +
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
          ],
          { stdio: "ignore", timeout: 8000 },
        );
      }
    } catch {
      // best-effort
    }
  }

  private async runPythonFunnel(batchId: string): Promise<void> {
    if (this.pythonFunnelLock || this.pythonChild) {
      throw new Error("Python funnel already running — refusing duplicate spawn");
    }
    // Belt-and-suspenders: never leave prior pause ghosts or orphan pythons around.
    this.killOrphanFunnelProcesses();
    this.sweepStaleWorkerJobs(batchId, "funnel spawn sweep");
    const pythonCandidates = [
      path.join(REPO_ROOT, ".venv", "Scripts", "python.exe"),
      path.join(REPO_ROOT, ".venv", "bin", "python"),
      process.platform === "win32" ? "python" : "python3",
    ];
    const pythonBin = pythonCandidates.find((p) => {
      try {
        if (p === "python" || p === "python3") return this.commandExists(p);
        return fs.existsSync(p);
      } catch {
        return false;
      }
    });
    if (!pythonBin) {
      throw new Error("Python runtime not found for build/calibration funnel");
    }

    const fileEnv = parseDotEnv();
    const childEnv: NodeJS.ProcessEnv = {
      ...process.env,
      ...fileEnv,
      FACTORY_DB_PATH: DB_PATH,
      FACTORY_ENV_PATH: ENV_PATH,
      PYTHONUTF8: "1",
      PYTHONUNBUFFERED: "1",
      BUILD_RACE_WIDTH: fileEnv.BUILD_RACE_WIDTH || process.env.BUILD_RACE_WIDTH || "1",
      BUILD_TEAM_MODE: fileEnv.BUILD_TEAM_MODE || process.env.BUILD_TEAM_MODE || "parallel",
      SPEC_RACE_WIDTH: fileEnv.SPEC_RACE_WIDTH || process.env.SPEC_RACE_WIDTH || "1",
      BUILD_SPEED_PROFILE: fileEnv.BUILD_SPEED_PROFILE || process.env.BUILD_SPEED_PROFILE || "throughput",
    };

    const script = `
import os, sys
sys.path.insert(0, ${JSON.stringify(REPO_ROOT)})
os.chdir(${JSON.stringify(REPO_ROOT)})
from dotenv import load_dotenv
load_dotenv(os.environ.get("FACTORY_ENV_PATH", ".env"), override=False)
import memory_db
memory_db.init_db()
from orchestrator import BatchFunnelEngine
batch = memory_db.get_batch(${JSON.stringify(batchId)})
if not batch:
    raise SystemExit("batch not found: " + ${JSON.stringify(batchId)})
memory_db.update_batch(${JSON.stringify(batchId)}, status="RUNNING", stop_reason="")
def _still_running():
    b = memory_db.get_batch(${JSON.stringify(batchId)}) or {}
    return str(b.get("status") or "").upper() not in {"PAUSED", "STOPPED", "RESET", "COMPLETED"}
# Drop any RUNNING job leftovers from a prior pause before work starts.
memory_db.interrupt_running_worker_jobs(batch_id=${JSON.stringify(batchId)}, reason="funnel spawn sweep")
engine = BatchFunnelEngine(
    batch=batch,
    should_continue=_still_running,
    progress_cb=lambda task_id, step, stage, action: print(f"[{stage} {step}] {action}", flush=True),
)
try:
    engine.run_funnel_batch(resume=True)
    print("PYTHON_FUNNEL_DONE", flush=True)
except Exception as exc:
    memory_db.update_batch(${JSON.stringify(batchId)}, status="PAUSED", stop_reason=("Transient funnel error: " + str(exc))[:500])
    print("PYTHON_FUNNEL_ERROR", str(exc), flush=True)
    raise
`;

    this.pythonFunnelLock = true;
    await new Promise<void>((resolve, reject) => {
      const child = spawn(pythonBin, ["-c", script], {
        cwd: REPO_ROOT,
        env: childEnv,
        stdio: ["ignore", "pipe", "pipe"],
      });
      this.pythonChild = child;
      let stderr = "";
      child.stdout?.on("data", (buf: Buffer) => {
        const line = buf.toString("utf8").trim();
        if (line) {
          this.current_action = line.slice(0, 220);
          logActivity(line.slice(0, 300), { batchId, level: "INFO" });
        }
      });
      child.stderr?.on("data", (buf: Buffer) => {
        stderr += buf.toString("utf8");
      });
      child.on("error", (err) => {
        this.pythonChild = null;
        this.pythonFunnelLock = false;
        reject(err);
      });
      child.on("close", (code) => {
        this.pythonChild = null;
        this.pythonFunnelLock = false;
        if (this.aborted) {
          resolve();
          return;
        }
        if (code === 0) resolve();
        else reject(new Error(`Python funnel exited ${code}: ${stderr.slice(-500)}`));
      });
    });
  }

  private async executeBatch(batch: Record<string, unknown>) {
    const db = getDb();
    const batchId = String(batch.batch_id);
    const genTotal = Number(batch.generate_candidates || 20);
    const concurrency = Math.max(1, Number(batch.concurrent_design || 4));
    const startedMs = Date.now();

    logActivity(
      `Started Batch ${batch.batch_name} (domain=${batch.domain}, candidates=${genTotal}, target=${batch.target_qualified})`,
      { batchId, step: 1, level: "INFO" },
    );

    try {
      // Keep design until candidate quota is filled or aborted (with retries for transient LLM failures).
      let guard = 0;
      while (!this.aborted && guard < 40) {
        const have = Number(db.prepare(`SELECT COUNT(*) AS cnt FROM tasks WHERE batch_id = ?`).get(batchId)?.cnt || 0);
        const stillNeeded = Math.max(0, genTotal - have);
        if (stillNeeded <= 0) break;
        const waveNeeded = stillNeeded;
        const waveConcurrency = Math.min(apiKeyPoolSize(), concurrency, waveNeeded);
        // Rebind needed for this wave via a local counter in workers:
        let waveIdx = 0;
        const runWaveWorker = async (slot: number) => {
          await this.sleep((slot - 1) * 1500);
          while (!this.aborted) {
            const myIdx = waveIdx++;
            if (myIdx >= waveNeeded) break;
            // Delegate to one design attempt using existing worker body by temporarily setting nextIdx/needed semantics:
            const taskId = `task_${crypto.randomBytes(5).toString("hex")}`;
            const jobId = `job_${crypto.randomBytes(5).toString("hex")}`;
            this.current_task_id = taskId;
            this.current_step = 1;
            this.current_action = `[Design-${slot}] Filling candidates (${have + myIdx + 1}/${genTotal})...`;
            db.prepare(
              `INSERT INTO worker_jobs (job_id, batch_id, task_id, worker_pool, worker_slot, role, step, status, detail, started_at, finished_at) VALUES (?, ?, ?, 'design', ?, 'Concept Architect & Ranker', 1, 'RUNNING', ?, ?, '')`,
            ).run(jobId, batchId, taskId, `design-${slot}`, "Calling LLM design agents...", utcNow());
            try {
              const concept = await this.callLlmDesign(
                batchId,
                taskId,
                String(batch.domain || "Mixed"),
                slot,
              );
              const score = Number(
                (concept.design_novelty * 25 + Math.min(5, concept.difficulty_clusters.length) * 5).toFixed(2),
              );
              const breakdown = {
                design_novelty: concept.design_novelty,
                independent_clusters: concept.difficulty_clusters.length,
                oracle_status: "PENDING",
                nop_status: "PENDING",
                mutation_coverage: "0/0",
                ref_runtime_margin: 1,
                prelim_solve_rate: 0,
                critic_solve_rate: 0,
                best_check_fraction: 0,
                failure_family_diversity: 0,
                patch_convergence: 0,
                red_team_recall: 0,
                ambiguity_failures: 0,
                package_quality: 0,
              };
              db.prepare(
                `INSERT INTO tasks (task_id, batch_id, task_name, domain, concept_summary, concepts_considered_json, difficulty_clusters_json, version, max_revisions, current_step, stage, ranking_score, ranking_breakdown_json, design_novelty, tokens_used, estimated_cost_usd, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 3, 'DESIGNING', ?, ?, ?, ?, ?, ?)`,
              ).run(
                taskId,
                batchId,
                concept.task_name,
                concept.domain,
                concept.concept_summary,
                JSON.stringify(concept.concepts_considered),
                JSON.stringify(concept.difficulty_clusters),
                Number(batch.max_revisions || 10),
                score,
                JSON.stringify(breakdown),
                concept.design_novelty,
                concept.tokens,
                concept.cost,
                utcNow(),
              );
              db.prepare(`INSERT INTO task_artifacts (task_id) VALUES (?)`).run(taskId);
              db.prepare(
                `UPDATE worker_jobs SET step = 3, status = 'DONE', detail = ?, finished_at = ? WHERE job_id = ?`,
              ).run(`Selected ${concept.task_name} (score=${score})`, utcNow(), jobId);
              logActivity(`Design selected ${concept.task_name} [${concept.domain}] (score=${score})`, {
                batchId,
                taskId,
                step: 3,
                level: "SUCCESS",
              });
            } catch (err) {
              const msg = err instanceof Error ? err.message : String(err);
              db.prepare(
                `UPDATE worker_jobs SET status = 'FAILED', detail = ?, finished_at = ? WHERE job_id = ?`,
              ).run(msg.slice(0, 300), utcNow(), jobId);
              logActivity(`Design worker error: ${msg}`, { batchId, taskId, step: 1, level: "ERROR" });
            }
            const elapsed = Number(((Date.now() - startedMs) / 1000).toFixed(1));
            db.prepare(`UPDATE batches SET elapsed_sec = ?, updated_at = ? WHERE batch_id = ?`).run(
              elapsed,
              utcNow(),
              batchId,
            );
            // Multi-key pool: keep waves tight; only brief pacing between designs.
            await this.sleep(apiKeyPoolSize() > 1 ? 250 : 1200);
          }
        };
        await Promise.all(Array.from({ length: waveConcurrency }, (_, idx) => runWaveWorker(idx + 1)));
        guard += 1;
        const after = Number(db.prepare(`SELECT COUNT(*) AS cnt FROM tasks WHERE batch_id = ?`).get(batchId)?.cnt || 0);
        if (after <= have) {
          logActivity(`Design wave made no progress (${after}/${genTotal}); backing off before retry`, {
            batchId,
            level: "WARN",
          });
          await this.sleep(apiKeyPoolSize() > 1 ? 2500 : 8000);
        }
      }

      if (this.aborted) {
        return;
      }

      this.current_step = 4;
      this.current_action = "Design funnel complete — continuing build/verify/calibration pipeline...";
      logActivity("Design funnel complete. Starting build & calibration funnel via Python orchestrator.", {
        batchId,
        step: 4,
        level: "INFO",
      });

      // Retry Python funnel in-place a few times before bubbling to the continuous loop.
      let funnelAttempts = 0;
      let lastFunnelErr: Error | null = null;
      while (!this.aborted && funnelAttempts < 3) {
        funnelAttempts += 1;
        try {
          await this.runPythonFunnel(batchId);
          const fresh = db.prepare(`SELECT * FROM batches WHERE batch_id = ?`).get(batchId);
          this.current_action = String(fresh?.stop_reason || "Funnel finished");
          logActivity(`Batch funnel finished: ${this.current_action}`, { batchId, level: "SUCCESS" });
          lastFunnelErr = null;
          break;
        } catch (funnelErr) {
          lastFunnelErr = funnelErr instanceof Error ? funnelErr : new Error(String(funnelErr));
          const msg = lastFunnelErr.message;
          this.last_error = msg;
          this.current_action = `Python funnel retry ${funnelAttempts}/3: ${msg.slice(0, 160)}`;
          logActivity(this.current_action, { batchId, step: 4, level: "WARN" });
          db.prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?`).run(
            `Auto-retry ${funnelAttempts}/3: ${msg}`.slice(0, 500),
            utcNow(),
            batchId,
          );
          if (funnelAttempts < 3 && !this.aborted) {
            await this.sleep(Math.min(60_000, 4000 * funnelAttempts));
            db.prepare(
              `UPDATE batches SET status = 'RUNNING', stop_reason = '', updated_at = ? WHERE batch_id = ?`,
            ).run(utcNow(), batchId);
          }
        }
      }
      if (lastFunnelErr) {
        throw lastFunnelErr;
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.last_error = msg;
      this.current_action = msg;
      db.prepare(`UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?`).run(
        msg.slice(0, 500),
        utcNow(),
        batchId,
      );
      logActivity(msg, { batchId, level: "ERROR" });
      throw err instanceof Error ? err : new Error(msg);
    }
  }
}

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
  // After Reset the board must stay empty even if a RESET batch row remains.
  const tasks =
    !activeBid || batchStatus === "RESET"
      ? []
      : db
          .prepare(
            `SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason, a.useful_components_json, a.package_files_json FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id WHERE t.batch_id = ? ORDER BY t.ranking_score DESC, t.updated_at DESC LIMIT 300`,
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
    (worker.current_task_id &&
      db.prepare(`SELECT * FROM tasks WHERE task_id = ?`).get(worker.current_task_id)) ||
    tasks[0] ||
    null;

  const diskBytes = cachedDiskUsageBytes();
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
    disk_usage_bytes: diskBytes,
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
        `SELECT * FROM learned_patterns ORDER BY COALESCE(weight_score, 1.0) DESC, success_count DESC, times_triggered DESC LIMIT 80`
      )
      .all(),
  };
}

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
  ]) {
    if (b[k] !== undefined && b[k] !== null) {
      updates[k] = String(b[k]).trim();
    }
  }
  for (const bk of ["AUTO_PACKAGE", "AUTO_ZIP", "AUTO_GIT_PUSH"]) {
    if (typeof b[bk] === "boolean") {
      updates[bk] = b[bk] ? "true" : "false";
    }
  }
  const rawKey = typeof b.OPENAI_API_KEY === "string" ? b.OPENAI_API_KEY.trim() : "";
  if (rawKey && !rawKey.includes("••••")) {
    updates.OPENAI_API_KEY = rawKey;
  }
  const rawKeys = typeof b.OPENAI_API_KEYS === "string" ? b.OPENAI_API_KEYS.trim() : "";
  if (rawKeys && !rawKeys.includes("••••")) {
    updates.OPENAI_API_KEYS = rawKeys;
    // Keep primary OPENAI_API_KEY as the first pool entry for compatibility.
    const first = rawKeys.split(/[\s,;]+/).map((s) => s.trim()).find(Boolean);
    if (first) updates.OPENAI_API_KEY = first;
  }
  writeDotEnv(updates);
  logActivity("Updated .env Autopilot settings from Control Room UI.");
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
      `SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason, a.audit_report_json, a.useful_components_json, a.package_files_json FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id WHERE t.task_id = ?`,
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
    blind_scoreboard: blindBoard,
    critic_runs: runs.filter((r) => Number(r.version) === version && String(r.slot).startsWith("critic-")),
    proxy_results: safeJson(task.proxy_results_json, []),
    mutation_results: safeJson(task.mutation_results_json, []),
    hardening_history: safeJson(task.hardening_history_json, []),
    frozen_hashes: safeJson(task.frozen_hashes_json, {}),
    ranking_breakdown: safeJson(task.ranking_breakdown_json, {}),
    retirement_dossier: safeJson(task.retirement_json, {}),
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
    .prepare(`SELECT t.task_name, a.package_dir FROM tasks t LEFT JOIN task_artifacts a ON t.task_id = a.task_id WHERE t.task_id = ?`)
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
  const resolved = path.resolve(pkgDir, relPath);
  if (!resolved.startsWith(path.resolve(pkgDir)) || !fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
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

export default router;
