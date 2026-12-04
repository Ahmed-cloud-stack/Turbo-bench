import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  BookOpen,
  Cpu,
  Download,
  FileCode2,
  GitBranch,
  Play,
  RotateCcw,
  Settings2,
  Square,
  Trash2,
  Zap,
} from 'lucide-react';

type TabKey = 'autopilot' | 'inspector' | 'memory' | 'settings';

interface StepItem {
  step: number;
  stage: string;
  label: string;
}

interface BatchRecord {
  batch_id: string;
  batch_name: string;
  domain: string;
  generate_candidates: number;
  target_qualified: number;
  tokens_used: number;
  estimated_cost_usd: number;
  elapsed_sec: number;
  status: string;
  stop_reason: string;
}

interface TaskRecord {
  task_id: string;
  task_name: string;
  domain: string;
  stage: string;
  current_step: number;
  version: number;
  ranking_score: number;
  oracle_reward: number | null;
  nop_reward: number | null;
  mutation_killed: number;
  mutation_total: number;
  blind_pass_count: number;
  solve_rate_critic: number;
  estimated_cost_usd: number;
  tokens_used: number;
  branch_name: string;
  commit_sha: string;
  archive_path: string;
  reject_reason: string;
}

interface WorkerJob {
  job_id: string;
  worker_pool: string;
  worker_slot: string;
  role: string;
  step: number;
  status: string;
  detail: string;
}

interface LogEntry {
  log_id: number;
  level: string;
  message: string;
}

interface InterventionRow {
  intervention_id: string;
  task_id: string;
  version_from: number;
  version_to: number;
  symptom: string;
  intervention_type: string;
  intervention_summary: string;
  clusters_added_json: string;
  solve_rate_before: number | null;
  solve_rate_after: number | null;
  outcome: string;
}

interface LearnedPatternRow {
  pattern_id: string;
  category: string;
  pattern_description: string;
  rule_prompt: string;
  times_triggered: number;
  success_count: number;
}

interface FactorySettings {
  OPENAI_BASE_URL: string;
  has_openai_api_key: boolean;
  openai_api_key_masked: string;
  api_key_pool_size?: number;
  api_key_pool_masked?: string[];
  MODEL_PROFILE: string;
  DESIGN_MODEL: string;
  MAIN_MODEL: string;
  TEST_AGENT_MODEL: string;
  BLIND_SOLVER_MODELS: string;
  PROXY_MODELS: string;
  TARGET_DOMAIN: string;
  GENERATE_CANDIDATES: number;
  TARGET_BATCH_SIZE: number;
  MAX_REVISIONS_PER_TASK: number;
  CONCURRENT_DESIGN_WORKERS: number;
  CONCURRENT_BUILDERS: number;
  CALIBRATION_WORKERS: number;
  PERFORMANCE_GRADERS: number;
  MAX_RUNTIME_HOURS: number;
  MAX_TOKEN_BUDGET: number;
  MAX_COST_USD: number;
  REPOSITORY_NAME: string;
  AUTO_PACKAGE: boolean;
  AUTO_ZIP: boolean;
  AUTO_GIT_PUSH: boolean;
  CUSTOM_GRADE_CMD: string;
  BUILD_TEAM_MODE?: string;
  MUTATION_KILL_FLOOR?: number;
  BLIND_PASS_THRESHOLD?: number;
  CRITIC_PASS_THRESHOLD?: number;
  STALL_TIMEOUT_SEC?: number;
  LLM_TIMEOUT_SEC?: number;
  IDEA_TEMPLATE?: string;
  FACTORY_MOCK_LLM?: boolean;
}

interface PreflightInfo {
  ok: boolean;
  mode: string;
  detail: string;
}

interface AcceptedExemplarRow {
  exemplar_id: string;
  task_name: string;
  domain: string;
  source: string;
  drive_folder_id: string;
  instruction_excerpt: string;
  format_blueprint: string;
  difficulty_clusters_json: string;
  file_list_json: string;
  imported_at: string;
}

interface StatusPayload {
  batch: BatchRecord | null;
  preflight?: PreflightInfo;
  worker: {
    active: boolean;
    status_label: string;
    current_action: string;
    pool_counts: { design: number; builder: number; calibration: number };
    worker_jobs: WorkerJob[];
  };
  disk_usage_bytes: number;
  stats: {
    total_tasks: number;
    active_count: number;
    qualified_count: number;
    retired_count: number;
    waiting_count: number;
    spare_count?: number;
    target_batch_size: number;
    stage_counts: Record<string, number>;
  };
  settings: FactorySettings;
  steps_catalog: StepItem[];
  active_task: TaskRecord | null;
  tasks: TaskRecord[];
  activity_logs: LogEntry[];
  interventions: InterventionRow[];
  learned_patterns: LearnedPatternRow[];
  accepted_exemplars?: AcceptedExemplarRow[];
}

interface CandidateDetailPayload {
  task: TaskRecord;
  steps_catalog: StepItem[];
  worker_tree: WorkerJob[];
  console_logs: LogEntry[];
  oracle_run: Record<string, unknown> | null;
  nop_run: Record<string, unknown> | null;
  oracle_runs?: Array<Record<string, unknown>>;
  nop_runs?: Array<Record<string, unknown>>;
  blind_scoreboard: Array<Record<string, unknown>>;
  critic_runs: Array<Record<string, unknown>>;
  proxy_results: Array<Record<string, unknown>>;
  mutation_results: Array<Record<string, unknown>>;
  frozen_hashes: Record<string, string>;
  ranking_breakdown: Record<string, unknown>;
  retirement_dossier: Record<string, unknown>;
  step_timings_ms?: Record<string, number>;
  fixture_results?: { passed?: boolean; fixtures?: Array<Record<string, unknown>> };
  auditor_results?: Record<string, unknown>;
  qc_evidence?: Record<string, unknown>;
  package_files: Array<{ path: string; bytes: number }>;
  diagnostics: Array<Record<string, unknown>>;
  interventions: InterventionRow[];
}

const STAGES = [
  'ALL',
  'DESIGNING',
  'SPARE',
  'BUILDING',
  'VERIFYING',
  'CALIBRATING',
  'HARDENING',
  'QUALIFIED',
  'RETIRED',
  'WAITING',
] as const;

function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1073741824) return `${(bytes / 1048576).toFixed(1)} MB`;
  return `${(bytes / 1073741824).toFixed(2)} GB`;
}

function formatDuration(sec: number) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${rem}s`;
  return `${rem}s`;
}

function stageBadgeClass(stage: string) {
  switch (stage) {
    case 'QUALIFIED':
      return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    case 'RETIRED':
      return 'bg-rose-500/15 text-rose-300 border-rose-500/40';
    case 'SPARE':
      return 'bg-slate-500/15 text-slate-300 border-slate-500/40';
    case 'HARDENING':
      return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    case 'CALIBRATING':
    case 'VERIFYING':
      return 'bg-purple-500/15 text-purple-300 border-purple-500/40';
    default:
      return 'bg-blue-500/15 text-blue-300 border-blue-500/40';
  }
}

const DEFAULT_IDEA_TEMPLATE = `Title / Slug: <short-kebab-case-slug>
Domain: <Systems | Algorithms | Security | Data | Scientific>
Core Task & CLI Contract:
- Implement or fix a Python 3.11 stdlib CLI at /app/deployed_program.py reading input files/flags and writing canonical JSON output.
Exact Invariants & Hard Reasoning Clusters (at least 3):
1. Exact arithmetic / zero-drift state transitions (use integer / Fraction arithmetic, no naive float accumulation).
2. Transactional nesting (BEGIN / SAVEPOINT / ROLLBACK / COMMIT with deterministic cleanup).
3. Bounded resource envelope (<= 256 MiB RAM, iterative algorithms, zero unbounded recursion).
Defect / Repair Scope (<100 changed lines in deployed_program.py):
- Fix broken boundary / rounding / tie-break rule, leaked savepoint mutation, or O(N^2) hotspot.`;

export default function App() {
  const [tab, setTab] = useState<TabKey>('autopilot');
  const [statusData, setStatusData] = useState<StatusPayload | null>(null);
  const [stageFilter, setStageFilter] = useState<string>('ALL');
  const [selectedTaskId, setSelectedTaskId] = useState<string>('');
  const [detail, setDetail] = useState<CandidateDetailPayload | null>(null);
  const [filePreview, setFilePreview] = useState<{ path: string; content: string }>({
    path: 'File Preview',
    content: 'Select a package file to inspect its contents.',
  });
  const [toast, setToast] = useState<{ msg: string; isError?: boolean } | null>(null);

  // Batch & Model form state (pre-filled with 10-15m Fast-Hard defaults)
  const [domain, setDomain] = useState('Mixed');
  const [genCandidates, setGenCandidates] = useState(4);
  const [targetQualified, setTargetQualified] = useState(2);
  const [maxRevisions, setMaxRevisions] = useState(4);
  const [designWorkers, setDesignWorkers] = useState(2);
  const [builders, setBuilders] = useState(2);
  const [calibWorkers, setCalibWorkers] = useState(2);
  const [perfGraders, setPerfGraders] = useState(3);
  const [maxHours, setMaxHours] = useState(24);
  const [maxTokens, setMaxTokens] = useState(5000000);
  const [maxCost, setMaxCost] = useState(50);
  const [repoName, setRepoName] = useState('harbor-tasks');
  const [modelProfile, setModelProfile] = useState('sensenova-6.8');
  const [customGradeCmd, setCustomGradeCmd] = useState('');
  const [buildTeamMode, setBuildTeamMode] = useState('parallel');
  const [mutationKillFloor, setMutationKillFloor] = useState(0.67);
  const [blindPassThreshold, setBlindPassThreshold] = useState(0.34);
  const [stallTimeoutSec, setStallTimeoutSec] = useState(300);
  const [llmTimeoutSec, setLlmTimeoutSec] = useState(120);
  const [ideaTemplate, setIdeaTemplate] = useState('');
  const [confirmReset, setConfirmReset] = useState(false);

  // Settings form state
  const [baseUrl, setBaseUrl] = useState('https://token.sensenova.ai/v1');
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [apiKeysInput, setApiKeysInput] = useState('');
  const [designModel, setDesignModel] = useState('sensenova-6.8-flash');
  const [mainModel, setMainModel] = useState('sensenova-6.8-flash');
  const [testModel, setTestModel] = useState('sensenova-6.8-flash');
  const [blindModels, setBlindModels] = useState(
    'sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash',
  );
  const [proxyModels, setProxyModels] = useState('sensenova-6.8-flash-lite');
  const [autoPkg, setAutoPkg] = useState(true);
  const [autoZip, setAutoZip] = useState(true);
  const [autoPush, setAutoPush] = useState(false);
  const [mockLlm, setMockLlm] = useState(false);

  // Local reference samples library state
  const [samplesBusy, setSamplesBusy] = useState(false);
  const [confirmDeleteExemplarId, setConfirmDeleteExemplarId] = useState('');
  const [exemplarPreview, setExemplarPreview] = useState<{
    exemplarId: string;
    taskName: string;
    path: string;
    content: string;
  } | null>(null);

  // Ref avoids stale closure: status poll runs on an interval and must NOT
  // overwrite local edits every 2.5s after the first settings hydrate.
  const formHydratedRef = useRef(false);

  const notify = (msg: string, isError = false) => {
    setToast({ msg, isError });
    window.setTimeout(() => setToast(null), 4000);
  };

  const applySettingsToForm = (s: StatusPayload['settings']) => {
    if (!s) return;
    setDomain(s.TARGET_DOMAIN || 'Mixed');
    setGenCandidates(s.GENERATE_CANDIDATES || 4);
    setTargetQualified(s.TARGET_BATCH_SIZE || 2);
    setMaxRevisions(s.MAX_REVISIONS_PER_TASK || 4);
    setDesignWorkers(s.CONCURRENT_DESIGN_WORKERS || 2);
    setBuilders(s.CONCURRENT_BUILDERS || 2);
    setCalibWorkers(s.CALIBRATION_WORKERS || 2);
    setPerfGraders(s.PERFORMANCE_GRADERS || 3);
    setMaxHours(s.MAX_RUNTIME_HOURS || 24);
    setMaxTokens(s.MAX_TOKEN_BUDGET || 5000000);
    setMaxCost(s.MAX_COST_USD || 50);
    setRepoName(s.REPOSITORY_NAME || 'harbor-tasks');
    setModelProfile(s.MODEL_PROFILE || 'sensenova-6.8');
    setCustomGradeCmd(s.CUSTOM_GRADE_CMD || '');
    setBuildTeamMode(s.BUILD_TEAM_MODE || 'parallel');
    setMutationKillFloor(s.MUTATION_KILL_FLOOR ?? 0.67);
    setBlindPassThreshold(s.BLIND_PASS_THRESHOLD ?? 0.34);
    setStallTimeoutSec(s.STALL_TIMEOUT_SEC ?? 300);
    setLlmTimeoutSec(s.LLM_TIMEOUT_SEC ?? 120);
    setIdeaTemplate(s.IDEA_TEMPLATE || '');

    setBaseUrl(s.OPENAI_BASE_URL || 'https://token.sensenova.ai/v1');
    setDesignModel(s.DESIGN_MODEL || 'sensenova-6.8-flash');
    setMainModel(s.MAIN_MODEL || 'sensenova-6.8-flash');
    setTestModel(s.TEST_AGENT_MODEL || 'sensenova-6.8-flash');
    setBlindModels(
      s.BLIND_SOLVER_MODELS ||
        'sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash',
    );
    setProxyModels(s.PROXY_MODELS || 'sensenova-6.8-flash-lite');
    setAutoPkg(Boolean(s.AUTO_PACKAGE));
    setAutoZip(Boolean(s.AUTO_ZIP));
    setAutoPush(Boolean(s.AUTO_GIT_PUSH));
    setMockLlm(Boolean(s.FACTORY_MOCK_LLM));
  };

  const fetchDetail = async (taskId: string) => {
    if (!taskId) return;
    try {
      const r = await fetch(`/api/candidates/${encodeURIComponent(taskId)}`);
      if (r.ok) {
        setDetail((await r.json()) as CandidateDetailPayload);
      }
    } catch {
      // ignore transient network errors
    }
  };

  const statusFetchedAtRef = useRef(Date.now());
  const statusInFlightRef = useRef(false);
  const [clockTick, setClockTick] = useState(0);

  const refreshStatus = async () => {
    if (statusInFlightRef.current) return;
    statusInFlightRef.current = true;
    try {
      const r = await fetch('/api/status', { cache: 'no-store' });
      if (!r.ok) return;
      const data = (await r.json()) as StatusPayload;
      statusFetchedAtRef.current = Date.now();
      setStatusData(data);

      if (!formHydratedRef.current && data.settings) {
        applySettingsToForm(data.settings);
        formHydratedRef.current = true;
      }

      const targetId = selectedTaskId || data.active_task?.task_id || '';
      if (targetId) {
        if (!selectedTaskId) setSelectedTaskId(targetId);
        void fetchDetail(targetId);
      }
    } catch {
      // ignore
    } finally {
      statusInFlightRef.current = false;
    }
  };


  // Steady board/metrics poll — independent of selected candidate.
  useEffect(() => {
    void refreshStatus();
    const timer = window.setInterval(() => void refreshStatus(), 1000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Smooth Runtime clock between polls while Autopilot is active.
  useEffect(() => {
    if (!statusData?.worker?.active) return;
    const timer = window.setInterval(() => setClockTick((n) => n + 1), 1000);
    return () => window.clearInterval(timer);
  }, [statusData?.worker?.active]);

  // Refresh inspector when the selected candidate changes.
  useEffect(() => {
    if (selectedTaskId) void fetchDetail(selectedTaskId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedTaskId]);

  const buildLaunchBody = () => ({
    TARGET_DOMAIN: domain,
    GENERATE_CANDIDATES: genCandidates,
    TARGET_BATCH_SIZE: targetQualified,
    MAX_REVISIONS_PER_TASK: maxRevisions,
    CONCURRENT_DESIGN_WORKERS: designWorkers,
    CONCURRENT_BUILDERS: builders,
    CALIBRATION_WORKERS: calibWorkers,
    PERFORMANCE_GRADERS: perfGraders,
    MAX_RUNTIME_HOURS: maxHours,
    MAX_TOKEN_BUDGET: maxTokens,
    MAX_COST_USD: maxCost,
    REPOSITORY_NAME: repoName,
    MODEL_PROFILE: modelProfile,
    CUSTOM_GRADE_CMD: customGradeCmd,
    BUILD_TEAM_MODE: buildTeamMode,
    MUTATION_KILL_FLOOR: mutationKillFloor,
    BLIND_PASS_THRESHOLD: blindPassThreshold,
    STALL_TIMEOUT_SEC: stallTimeoutSec,
    LLM_TIMEOUT_SEC: llmTimeoutSec,
    IDEA_TEMPLATE: ideaTemplate,
  });

  const handleApplyFastHardPreset = () => {
    setGenCandidates(4);
    setTargetQualified(2);
    setMaxRevisions(4);
    setDesignWorkers(2);
    setBuilders(2);
    setCalibWorkers(2);
    setPerfGraders(3);
    setBuildTeamMode('parallel');
    setStallTimeoutSec(300);
    setLlmTimeoutSec(120);
    if (!statusData?.preflight?.ok && !customGradeCmd.trim()) {
      setCustomGradeCmd('python3 engine/local_grader.py {task_dir} {agent_mode}');
    }
    notify('Applied 10-15 min Fast-Hard preset (4 candidates, 2 builders, 3 parallel graders, 120s LLM timeout).');
  };

  const handlePreFillIdeaTemplate = () => {
    setIdeaTemplate(DEFAULT_IDEA_TEMPLATE);
    notify('Pre-filled Hard Harbor Idea Blueprint template — edit your idea or start directly.');
  };

  const postAction = async (url: string, body?: unknown) => {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body ?? {}),
    });
    const d = (await r.json().catch(() => ({}))) as { detail?: string };
    if (!r.ok) {
      throw new Error(d.detail || `Request failed (${r.status})`);
    }
    return d;
  };

  const handleStartBatch = async () => {
    try {
      await postAction('/api/autopilot/start', buildLaunchBody());
      notify('24/7 Autopilot batch started.');
      await refreshStatus();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to start batch';
      notify(msg, true);
      if (msg.includes('OPENAI_API_KEY')) {
        setTab('settings');
      }
    }
  };

  const handleRunOne = async () => {
    try {
      await postAction('/api/autopilot/run-one', buildLaunchBody());
      notify('Started single-task funnel run.');
      await refreshStatus();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to start single task';
      notify(msg, true);
      if (msg.includes('OPENAI_API_KEY')) {
        setTab('settings');
      }
    }
  };

  const handleResume = async () => {
    try {
      await postAction('/api/autopilot/resume');
      notify('Resumed batch from SQLite WAL.');
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Failed to resume', true);
    }
  };

  const handleStop = async () => {
    try {
      await postAction('/api/autopilot/stop');
      notify('Autopilot paused cleanly.');
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Failed to pause', true);
    }
  };

  const handleResetConfirmed = async () => {
    setConfirmReset(false);
    try {
      const d = (await postAction('/api/autopilot/reset')) as {
        removed?: number;
        tasks_remaining?: number;
      };
      setSelectedTaskId('');
      setDetail(null);
      setStageFilter('ALL');
      setStatusData((prev) =>
        prev
          ? {
              ...prev,
              tasks: [],
              active_task: null,
              stats: {
                ...prev.stats,
                total_tasks: 0,
                active_count: 0,
                qualified_count: 0,
                retired_count: 0,
                waiting_count: 0,
                spare_count: 0,
                target_batch_size: prev.stats.target_batch_size,
                stage_counts: {
                  WAITING: 0,
                  DESIGNING: 0,
                  SPARE: 0,
                  BUILDING: 0,
                  VERIFYING: 0,
                  CALIBRATING: 0,
                  HARDENING: 0,
                  QUALIFIED: 0,
                  RETIRED: 0,
                },
              },
            }
          : prev,
      );
      notify(
        `Reset done — removed ${d.removed ?? 0} candidate(s). Board empty (${d.tasks_remaining ?? 0} left); learned patterns preserved.`,
      );
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Failed to reset', true);
    }
  };

  const handleSaveSettings = async () => {
    try {
      await postAction('/api/settings', {
        ...buildLaunchBody(),
        OPENAI_BASE_URL: baseUrl,
        OPENAI_API_KEY: apiKeyInput,
        OPENAI_API_KEYS: apiKeysInput,
        DESIGN_MODEL: designModel,
        MAIN_MODEL: mainModel,
        TEST_AGENT_MODEL: testModel,
        BLIND_SOLVER_MODELS: blindModels,
        PROXY_MODELS: proxyModels,
        AUTO_PACKAGE: autoPkg,
        AUTO_ZIP: autoZip,
        AUTO_GIT_PUSH: autoPush,
        FACTORY_MOCK_LLM: mockLlm,
      });
      setApiKeyInput('');
      setApiKeysInput('');
      // Keep the values the user just saved; do not re-clobber from poll.
      formHydratedRef.current = true;
      notify('Saved .env Autopilot configuration.');
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Save failed', true);
    }
  };

  const handleSyncLocalSamples = async () => {
    setSamplesBusy(true);
    try {
      const r = await fetch('/api/exemplars/sync', { method: 'POST' });
      const d = (await r.json().catch(() => ({}))) as {
        detail?: string;
        imported_count?: number;
      };
      if (!r.ok) {
        throw new Error(d.detail || `Sync failed (${r.status})`);
      }
      notify(`Synced ${d.imported_count ?? 0} local reference sample(s).`);
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Failed to sync local samples', true);
    } finally {
      setSamplesBusy(false);
    }
  };

  const handleDeleteExemplar = async (exemplarId: string) => {
    setConfirmDeleteExemplarId('');
    try {
      const r = await fetch(`/api/exemplars/${encodeURIComponent(exemplarId)}`, {
        method: 'DELETE',
      });
      if (!r.ok) {
        const d = (await r.json().catch(() => ({}))) as { detail?: string };
        throw new Error(d.detail || 'Delete failed');
      }
      if (exemplarPreview?.exemplarId === exemplarId) {
        setExemplarPreview(null);
      }
      notify('Removed exemplar from factory memory.');
      await refreshStatus();
    } catch (e) {
      notify(e instanceof Error ? e.message : 'Failed to remove exemplar', true);
    }
  };

  const batch = statusData?.batch;
  const stats = statusData?.stats;
  const worker = statusData?.worker;
  const pools = worker?.pool_counts ?? { design: 0, builder: 0, calibration: 0 };
  const liveRuntimeSec = (() => {
    const base = Number(batch?.elapsed_sec ?? 0);
    if (!worker?.active) return base;
    // clockTick forces a re-render each second while running.
    void clockTick;
    const drift = Math.max(0, (Date.now() - statusFetchedAtRef.current) / 1000);
    return base + drift;
  })();
  const filteredTasks = (statusData?.tasks ?? []).filter(
    (t) => stageFilter === 'ALL' || t.stage === stageFilter,
  );

  return (
    <div className="min-h-screen bg-[#070b12] text-[#e6edf7] font-sans text-sm">
      {/* STICKY CONTROL HEADER */}
      <header className="sticky top-0 z-30 border-b border-[#233047] bg-[#070b12]/95 backdrop-blur px-5 py-3">
        <div className="max-w-[1480px] mx-auto flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <Cpu className="w-5 h-5 text-blue-400" />
            <span className="font-bold text-base tracking-tight">
              24/7 Autopilot Harbor Benchmark Factory
            </span>
            <span
              className={`px-2.5 py-0.5 rounded text-xs font-mono font-semibold border ${
                worker?.active
                  ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                  : 'bg-[#141c2c] text-[#8b9bb4] border-[#233047]'
              }`}
            >
              {worker?.status_label || 'IDLE'}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleStartBatch}
              data-testid="button-start-autopilot"
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 text-[#052318] font-bold text-xs cursor-pointer"
            >
              <Play className="w-3.5 h-3.5" /> Start 24/7 Autopilot
            </button>
            <button
              type="button"
              onClick={handleResume}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/50 text-amber-200 font-semibold text-xs cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" /> Resume Batch
            </button>
            <button
              type="button"
              onClick={handleStop}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-rose-500/15 hover:bg-rose-500/25 border border-rose-500/50 text-rose-200 font-semibold text-xs cursor-pointer"
            >
              <Square className="w-3.5 h-3.5" /> Stop
            </button>
            {!confirmReset ? (
              <button
                type="button"
                onClick={() => setConfirmReset(true)}
                data-testid="button-reset-autopilot"
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#141c2c] hover:bg-rose-500/20 border border-[#233047] hover:border-rose-500/50 text-[#c9d4e5] hover:text-rose-200 font-semibold text-xs cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" /> Reset
              </button>
            ) : (
              <span className="inline-flex items-center gap-1">
                <button
                  type="button"
                  onClick={handleResetConfirmed}
                  data-testid="button-confirm-reset"
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md bg-rose-600 hover:bg-rose-500 text-white font-bold text-xs cursor-pointer"
                >
                  Confirm Reset
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmReset(false)}
                  className="px-2 py-1.5 rounded-md bg-[#141c2c] border border-[#233047] text-[#8b9bb4] text-xs cursor-pointer"
                >
                  Cancel
                </button>
              </span>
            )}
            <a
              href="/api/export"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[#141c2c] hover:bg-[#1b263b] border border-[#233047] text-[#e6edf7] font-semibold text-xs"
            >
              <Download className="w-3.5 h-3.5" /> Export Qualified .zip
            </a>
          </div>
        </div>

        {/* 11-METRIC SUMMARY HEADER */}
        <div className="max-w-[1480px] mx-auto mt-3 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-11 gap-2">
          {[
            ['Batch', batch ? batch.batch_name : 'No Batch'],
            ['Runtime', formatDuration(liveRuntimeSec)],
            ['Candidates', `${stats?.total_tasks ?? 0} / ${batch?.generate_candidates ?? genCandidates}`],
            ['Active', String(stats?.active_count ?? 0)],
            ['Qualified', `${stats?.qualified_count ?? 0} / ${stats?.target_batch_size ?? targetQualified}`],
            ['Retired', String(stats?.retired_count ?? 0)],
            [
              'Wait/Spare',
              `${stats?.waiting_count ?? 0} / ${stats?.spare_count ?? stats?.stage_counts?.SPARE ?? 0}`,
            ],
            ['API Tokens', Number(batch?.tokens_used ?? 0).toLocaleString()],
            ['Est. Cost', `$${Number(batch?.estimated_cost_usd ?? 0).toFixed(2)}`],
            ['Disk Usage', formatBytes(statusData?.disk_usage_bytes ?? 0)],
            ['Workers', `D:${pools.design} B:${pools.builder} C:${pools.calibration}`],
          ].map(([label, val]) => (
            <div key={label} className="bg-[#0e1420] border border-[#233047] rounded px-2.5 py-1.5">
              <div className="text-[10px] uppercase tracking-wider text-[#8b9bb4]">{label}</div>
              <div className="font-mono text-xs font-bold truncate mt-0.5">{val}</div>
            </div>
          ))}
        </div>
      </header>

      <main className="max-w-[1480px] mx-auto px-5 py-5 pb-16">
        {/* NAV TABS */}
        <div className="flex flex-wrap gap-2 border-b border-[#233047] pb-3 mb-5">
          {(
            [
              ['autopilot', 'Autopilot & Funnel Board', Zap],
              ['inspector', 'Candidate Inspector (14 Views)', FileCode2],
              [
                'memory',
                `Learning Memory & Samples (${statusData?.accepted_exemplars?.length ?? 0})`,
                BookOpen,
              ],
              ['settings', 'Models & Env Settings', Settings2],
            ] as const
          ).map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              onClick={() => setTab(key)}
              className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md border text-xs font-semibold cursor-pointer ${
                tab === key
                  ? 'bg-blue-500/20 border-blue-500 text-white'
                  : 'bg-[#0e1420] border-[#233047] text-[#8b9bb4] hover:text-white'
              }`}
            >
              <Icon className="w-3.5 h-3.5" /> {label}
            </button>
          ))}
        </div>

        {/* INFRA PREFLIGHT BANNER */}
        {statusData?.preflight && !statusData.preflight.ok && (
          <div className="mb-4 p-3 rounded-lg border border-rose-500/40 bg-rose-500/10 flex flex-wrap items-center justify-between gap-3">
            <span className="text-rose-200 text-xs font-mono">
              {statusData.preflight.detail}
            </span>
            <button
              type="button"
              onClick={() => {
                setCustomGradeCmd('python3 engine/local_grader.py {task_dir} {agent_mode}');
                notify('Filled local Harbor-compatible grader command — click Start or Save.');
              }}
              className="px-3 py-1 rounded bg-rose-500 text-white font-bold text-xs cursor-pointer"
            >
              Use Local Grader Cmd
            </button>
          </div>
        )}

        {/* KEY WARNING IF UNCONFIGURED */}
        {statusData && !statusData.settings?.has_openai_api_key && (
          <div className="mb-4 p-3 rounded-lg border border-amber-500/40 bg-amber-500/10 flex flex-wrap items-center justify-between gap-3">
            <span className="text-amber-200 text-xs">
              Configure <strong>OPENAI_API_KEY / OPENAI_API_KEYS</strong> in Models &amp; Env Settings before clicking{' '}
              <strong>Start 24/7 Autopilot</strong>.
            </span>
            <button
              type="button"
              onClick={() => setTab('settings')}
              className="px-3 py-1 rounded bg-amber-500 text-black font-bold text-xs cursor-pointer"
            >
              Configure API Key
            </button>
          </div>
        )}

        {/* TAB 1: ONE-CLICK WORKFLOW & STAGE FUNNEL */}
        {tab === 'autopilot' && (
          <div className="space-y-4">
            <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
              <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="font-bold text-sm">One-Click 24/7 Autopilot Batch Configurator</h2>
                  <button
                    type="button"
                    onClick={() => setTab('memory')}
                    className="px-2 py-0.5 rounded bg-blue-500/15 border border-blue-500/40 text-blue-200 font-mono text-[11px] cursor-pointer hover:bg-blue-500/25"
                  >
                    Reference Samples: {statusData?.accepted_exemplars?.length ?? 0} active
                  </button>
                  <button
                    type="button"
                    onClick={handleApplyFastHardPreset}
                    className="px-2 py-0.5 rounded bg-emerald-500/15 border border-emerald-500/40 text-emerald-200 font-mono text-[11px] cursor-pointer hover:bg-emerald-500/25"
                  >
                    Apply 10–15m Fast-Hard Preset
                  </button>
                </div>
                <span className="font-mono text-xs text-[#8b9bb4]">
                  {worker?.current_action || 'Idle'}
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-7 gap-3">
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Domain</label>
                  <select
                    value={domain}
                    onChange={(e) => setDomain(e.target.value)}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs"
                  >
                    {['Mixed', 'Security', 'Systems', 'Algorithms', 'Scientific', 'Data', 'Web'].map((d) => (
                      <option key={d} value={d}>
                        {d}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Generate Candidates
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={200}
                    value={genCandidates}
                    onChange={(e) => setGenCandidates(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Final Qualified Tasks
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={targetQualified}
                    onChange={(e) => setTargetQualified(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Max Revisions/Task
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={25}
                    value={maxRevisions}
                    onChange={(e) => setMaxRevisions(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Design Workers
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={16}
                    value={designWorkers}
                    onChange={(e) => setDesignWorkers(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Concurrent Builders
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={12}
                    value={builders}
                    onChange={(e) => setBuilders(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Calibration Workers
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={12}
                    value={calibWorkers}
                    onChange={(e) => setCalibWorkers(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Perf Graders
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={4}
                    value={perfGraders}
                    onChange={(e) => setPerfGraders(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Max Runtime (Hrs)
                  </label>
                  <input
                    type="number"
                    step={0.5}
                    value={maxHours}
                    onChange={(e) => setMaxHours(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Max Token Budget
                  </label>
                  <input
                    type="number"
                    step={50000}
                    value={maxTokens}
                    onChange={(e) => setMaxTokens(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Max API Budget ($)
                  </label>
                  <input
                    type="number"
                    step={1}
                    value={maxCost}
                    onChange={(e) => setMaxCost(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Repository</label>
                  <input
                    type="text"
                    value={repoName}
                    onChange={(e) => setRepoName(e.target.value)}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Model Profile</label>
                  <input
                    type="text"
                    value={modelProfile}
                    onChange={(e) => setModelProfile(e.target.value)}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                    Custom Grade Cmd
                  </label>
                  <input
                    type="text"
                    value={customGradeCmd}
                    onChange={(e) => setCustomGradeCmd(e.target.value)}
                    placeholder="Optional (default harbor)"
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Team Mode</label>
                  <select
                    value={buildTeamMode}
                    onChange={(e) => setBuildTeamMode(e.target.value)}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs"
                  >
                    <option value="parallel">parallel</option>
                    <option value="swarm">swarm</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Kill Floor</label>
                  <input
                    type="number"
                    step={0.05}
                    min={0.3}
                    max={1}
                    value={mutationKillFloor}
                    onChange={(e) => setMutationKillFloor(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Blind Cap</label>
                  <input
                    type="number"
                    step={0.05}
                    min={0}
                    max={1}
                    value={blindPassThreshold}
                    onChange={(e) => setBlindPassThreshold(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">Stall Sec</label>
                  <input
                    type="number"
                    step={30}
                    min={60}
                    max={3600}
                    value={stallTimeoutSec}
                    onChange={(e) => setStallTimeoutSec(Number(e.target.value))}
                    className="w-full bg-[#141c2c] border border-[#233047] rounded px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
              </div>

              <div className="mt-4 bg-[#141c2c]/60 border border-[#233047] rounded-md p-3">
                <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
                  <label className="text-[11px] uppercase text-[#8b9bb4] font-semibold">
                    New Task Idea Blueprint (Optional — Pre-filled Template or Custom Idea)
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={handlePreFillIdeaTemplate}
                      className="px-2.5 py-1 rounded bg-blue-500/15 border border-blue-500/40 text-blue-200 hover:bg-blue-500/25 text-[11px] font-semibold cursor-pointer"
                    >
                      Pre-Fill Hard Idea Template
                    </button>
                    {ideaTemplate && (
                      <button
                        type="button"
                        onClick={() => setIdeaTemplate('')}
                        className="px-2.5 py-1 rounded bg-[#0e1420] border border-[#233047] text-[#8b9bb4] hover:text-white text-[11px] cursor-pointer"
                      >
                        Clear (Autonomous Mining)
                      </button>
                    )}
                  </div>
                </div>
                <textarea
                  rows={4}
                  value={ideaTemplate}
                  onChange={(e) => setIdeaTemplate(e.target.value)}
                  placeholder="Leave blank for autonomous idea mining from your 5 reference samples, or click 'Pre-Fill Hard Idea Template' to drop in a custom task idea and skip brainstorming."
                  className="w-full bg-[#0a0f18] border border-[#233047] rounded px-3 py-2 text-xs font-mono text-[#e6edf7] placeholder:text-[#64748b]"
                />
              </div>

              {(builders >= 4 || maxRevisions > 6) && (
                <div className="mt-3 px-3 py-2 rounded border border-amber-500/40 bg-amber-500/10 text-amber-200 text-xs flex flex-wrap items-center justify-between gap-2">
                  <span>
                    High concurrency ({builders} builders, {maxRevisions} revisions) can trigger API timeouts/empty thinking outputs — use <strong>Apply 10–15m Fast-Hard Preset</strong> (2 builders) for fastest completion.
                  </span>
                  <button
                    type="button"
                    onClick={handleApplyFastHardPreset}
                    className="px-2.5 py-1 rounded bg-amber-500 text-black font-bold text-[11px] cursor-pointer"
                  >
                    Switch to 2 Builders
                  </button>
                </div>
              )}

              <div className="flex flex-wrap gap-2 mt-4">
                <button
                  type="button"
                  onClick={handleStartBatch}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-md bg-emerald-500 hover:bg-emerald-400 text-[#052318] font-bold text-xs cursor-pointer"
                >
                  <Play className="w-3.5 h-3.5" /> Start 24/7 Autopilot
                </button>
                <button
                  type="button"
                  onClick={handleRunOne}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-blue-600 hover:bg-blue-500 text-white font-semibold text-xs cursor-pointer"
                >
                  Run Single Task
                </button>
                <button
                  type="button"
                  onClick={handleResume}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-amber-500/15 border border-amber-500/50 text-amber-200 font-semibold text-xs cursor-pointer"
                >
                  Resume Interrupted Batch
                </button>
                {!confirmReset ? (
                  <button
                    type="button"
                    onClick={() => setConfirmReset(true)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-[#141c2c] border border-[#233047] hover:border-rose-500/50 text-[#c9d4e5] hover:text-rose-200 font-semibold text-xs cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" /> Reset Stuck Candidates
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={handleResetConfirmed}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-md bg-rose-600 hover:bg-rose-500 text-white font-bold text-xs cursor-pointer"
                  >
                    Confirm Wipe Board (Keep Patterns)
                  </button>
                )}
              </div>
            </section>

            {/* STAGE FUNNEL BOARD */}
            <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
              <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                <h2 className="font-bold text-sm">
                  Mining Funnel &amp; Candidate Leaderboard (14-Factor Live Ranking)
                </h2>
                <span className="text-xs text-[#8b9bb4]">
                  Click a candidate to open all 14 views or its Retirement Dossier
                </span>
              </div>

              <div className="flex flex-wrap gap-1.5 mb-3">
                {STAGES.map((stg) => {
                  const cnt =
                    stg === 'ALL'
                      ? stats?.total_tasks ?? 0
                      : stats?.stage_counts?.[stg] ?? 0;
                  return (
                    <button
                      key={stg}
                      type="button"
                      onClick={() => setStageFilter(stg)}
                      className={`px-2.5 py-1 rounded font-mono text-xs border cursor-pointer ${
                        stageFilter === stg
                          ? 'bg-blue-500/20 border-blue-500 text-white font-bold'
                          : 'bg-[#141c2c] border-[#233047] text-[#8b9bb4]'
                      }`}
                    >
                      {stg} ({cnt})
                    </button>
                  );
                })}
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-[#233047] text-[#8b9bb4] uppercase text-[11px]">
                      <th className="py-2 px-2">Rank / Score</th>
                      <th className="py-2 px-2">Candidate</th>
                      <th className="py-2 px-2">Domain</th>
                      <th className="py-2 px-2">Stage</th>
                      <th className="py-2 px-2">Step</th>
                      <th className="py-2 px-2">Rev</th>
                      <th className="py-2 px-2">Oracle / NOP</th>
                      <th className="py-2 px-2">Mutants</th>
                      <th className="py-2 px-2">Blind</th>
                      <th className="py-2 px-2">Critic</th>
                      <th className="py-2 px-2">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredTasks.length === 0 ? (
                      <tr>
                        <td colSpan={11} className="py-6 text-center text-[#8b9bb4]">
                          No candidates in this stage yet. Click Start 24/7 Autopilot above.
                        </td>
                      </tr>
                    ) : (
                      filteredTasks.map((t, i) => (
                        <tr
                          key={t.task_id}
                          onClick={() => {
                            setSelectedTaskId(t.task_id);
                            setTab('inspector');
                          }}
                          className="border-b border-[#233047]/60 hover:bg-blue-500/10 cursor-pointer"
                        >
                          <td className="py-2 px-2 font-mono">
                            #{i + 1} ({Number(t.ranking_score || 0).toFixed(1)})
                          </td>
                          <td className="py-2 px-2 font-mono font-semibold">{t.task_name}</td>
                          <td className="py-2 px-2">{t.domain}</td>
                          <td className="py-2 px-2">
                            <span
                              className={`px-2 py-0.5 rounded border text-[11px] font-mono font-bold ${stageBadgeClass(
                                t.stage,
                              )}`}
                            >
                              {t.stage}
                            </span>
                          </td>
                          <td className="py-2 px-2 font-mono">{t.current_step}/20</td>
                          <td className="py-2 px-2 font-mono">v{t.version}</td>
                          <td className="py-2 px-2 font-mono">
                            {t.oracle_reward ?? '-'} / {t.nop_reward ?? '-'}
                          </td>
                          <td className="py-2 px-2 font-mono">
                            {t.mutation_killed}/{t.mutation_total}
                          </td>
                          <td className="py-2 px-2 font-mono">{t.blind_pass_count}/5</td>
                          <td className="py-2 px-2 font-mono">
                            {Number(t.solve_rate_critic || 0).toFixed(2)}
                          </td>
                          <td className="py-2 px-2 font-mono">
                            ${Number(t.estimated_cost_usd || 0).toFixed(3)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>

            {/* WORKER TREE & LIVE CONSOLE */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                <h2 className="font-bold text-sm mb-3 flex items-center gap-2">
                  <GitBranch className="w-4 h-4 text-blue-400" /> Controller Worker Tree
                </h2>
                <div className="max-h-72 overflow-y-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-[#233047] text-[#8b9bb4] uppercase text-[11px]">
                        <th className="py-1.5 px-2">Pool / Slot</th>
                        <th className="py-1.5 px-2">Role</th>
                        <th className="py-1.5 px-2">Status</th>
                        <th className="py-1.5 px-2">Detail</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(worker?.worker_jobs ?? []).slice(0, 20).map((j) => (
                        <tr key={j.job_id} className="border-b border-[#233047]/50">
                          <td className="py-1.5 px-2 font-mono">
                            {j.worker_pool}/{j.worker_slot}
                          </td>
                          <td className="py-1.5 px-2">{j.role}</td>
                          <td className="py-1.5 px-2 font-mono">{j.status}</td>
                          <td className="py-1.5 px-2 text-[#8b9bb4]">{j.detail}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                <h2 className="font-bold text-sm mb-3 flex items-center gap-2">
                  <Activity className="w-4 h-4 text-emerald-400" /> Live Factory Console
                </h2>
                <div className="bg-[#04070c] border border-[#233047] rounded p-3 font-mono text-[11.5px] h-72 overflow-y-auto space-y-1">
                  {(statusData?.activity_logs ?? []).map((l) => (
                    <div
                      key={l.log_id}
                      className={
                        l.level === 'SUCCESS'
                          ? 'text-emerald-400'
                          : l.level === 'WARN'
                            ? 'text-amber-300'
                            : l.level === 'ERROR'
                              ? 'text-rose-400'
                              : 'text-slate-300'
                      }
                    >
                      {l.message}
                    </div>
                  ))}
                </div>
              </section>
            </div>
          </div>
        )}

        {/* TAB 2: CANDIDATE INSPECTOR (ALL 14 VIEWS + RETIREMENT DOSSIER) */}
        {tab === 'inspector' && (
          <div className="space-y-4">
            <div className="bg-[#0e1420] border border-[#233047] rounded-lg p-4 flex flex-wrap items-center justify-between gap-3">
              <div className="font-bold text-sm">
                {detail ? `${detail.task.task_name} · v${detail.task.version} (${detail.task.stage})` : 'Select a candidate'}
              </div>
              <select
                value={selectedTaskId}
                onChange={(e) => setSelectedTaskId(e.target.value)}
                className="bg-[#141c2c] border border-[#233047] rounded px-3 py-1.5 text-xs font-mono"
              >
                <option value="">Choose candidate...</option>
                {(statusData?.tasks ?? []).map((t) => (
                  <option key={t.task_id} value={t.task_id}>
                    #{Number(t.ranking_score || 0).toFixed(1)} · {t.task_name} ({t.stage})
                  </option>
                ))}
              </select>
            </div>

            {detail && (
              <>
                {(detail.task.stage === 'RETIRED' || Boolean(detail.retirement_dossier?.reason)) && (
                  <div className="bg-rose-500/10 border border-rose-500/40 rounded-lg p-4">
                    <h3 className="font-bold text-rose-300 mb-2">Retirement Dossier</h3>
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-xs">
                      <div className="bg-[#0e1420] p-2.5 rounded border border-[#233047]">
                        <div className="text-[#8b9bb4] uppercase text-[10px]">Reason</div>
                        <div>{String(detail.retirement_dossier.reason || detail.task.reject_reason || '-')}</div>
                      </div>
                      <div className="bg-[#0e1420] p-2.5 rounded border border-[#233047]">
                        <div className="text-[#8b9bb4] uppercase text-[10px]">Calibration Evidence</div>
                        <div>{String(detail.retirement_dossier.calibration_evidence || '-')}</div>
                      </div>
                      <div className="bg-[#0e1420] p-2.5 rounded border border-[#233047]">
                        <div className="text-[#8b9bb4] uppercase text-[10px]">Lessons Learned</div>
                        <div>{String(detail.retirement_dossier.lessons_learned || '-')}</div>
                      </div>
                    </div>
                  </div>
                )}

                <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                  <h3 className="font-bold text-sm mb-3">1. 20-Step Lifecycle Progress</h3>
                  <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-5 gap-2">
                    {detail.steps_catalog.map((s) => (
                      <div
                        key={s.step}
                        className={`p-2 rounded border text-xs ${
                          s.step < detail.task.current_step || detail.task.stage === 'QUALIFIED'
                            ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-200'
                            : s.step === detail.task.current_step
                              ? 'bg-blue-500/20 border-blue-500 text-white'
                              : 'bg-[#141c2c] border-[#233047] text-[#8b9bb4]'
                        }`}
                      >
                        {s.step}. {s.label}
                      </div>
                    ))}
                  </div>
                </section>

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                    <h3 className="font-bold text-sm mb-2">5-8. Hard QUALIFY Gates, Fixtures, Mutations &amp; Blind 1-5</h3>
                    <div className="font-mono text-xs space-y-1 max-h-64 overflow-y-auto">
                      <div>
                        Oracle (x2):{' '}
                        {Array.isArray(detail.oracle_runs) && detail.oracle_runs.length > 0
                          ? detail.oracle_runs.map((r, idx) => `#${idx + 1}=${String(r.reward)}`).join(' ')
                          : String(detail.oracle_run?.run_status || 'Pending')}
                      </div>
                      <div>
                        NOP (x2):{' '}
                        {Array.isArray(detail.nop_runs) && detail.nop_runs.length > 0
                          ? detail.nop_runs.map((r, idx) => `#${idx + 1}=${String(r.reward)}`).join(' ')
                          : String(detail.nop_run?.run_status || 'Pending')}
                      </div>
                      {detail.fixture_results?.fixtures && (
                        <div className="text-sky-300">
                          Fixture Matrix:{' '}
                          {detail.fixture_results.fixtures
                            .map((f) => `${String(f.name)}:${f.rejected ? 'REJECTED' : 'LEAKED'}`)
                            .join(' | ')}
                        </div>
                      )}
                      {detail.auditor_results && Object.keys(detail.auditor_results).length > 0 && (
                        <div className="text-purple-300">
                          Auditors: align={String(detail.auditor_results.alignment_passed)} | essential=
                          {String(detail.auditor_results.essential_difficulty_passed)} | ambiguity=
                          {String(detail.auditor_results.ambiguity_failures ?? 0)}
                        </div>
                      )}
                      {detail.blind_scoreboard.map((b) => (
                        <div key={String(b.slot)}>
                          {String(b.slot)} | {String(b.model_name)} | {String(b.run_status)} | patch={String(b.patch_lines)}/100
                        </div>
                      ))}
                      {detail.mutation_results.map((m, idx) => (
                        <div key={idx}>
                          Mutant {String(m.name)}: {m.killed ? 'KILLED' : 'SURVIVED'}
                        </div>
                      ))}
                    </div>
                  </section>

                  <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                    <h3 className="font-bold text-sm mb-2">9-12. Step Timers (ms), qc_evidence.json &amp; Frozen Hashes</h3>
                    <div className="font-mono text-xs space-y-1 max-h-64 overflow-y-auto">
                      {detail.step_timings_ms && Object.keys(detail.step_timings_ms).length > 0 && (
                        <div className="text-emerald-300 mb-1">
                          Timings:{' '}
                          {Object.entries(detail.step_timings_ms)
                            .map(([k, v]) => `${k}=${v}ms`)
                            .join(' · ')}
                        </div>
                      )}
                      {detail.qc_evidence &&
                        typeof detail.qc_evidence.qualify_decision === 'object' &&
                        detail.qc_evidence.qualify_decision !== null && (
                          <div className="p-2 rounded bg-[#04070c] border border-[#233047] mb-1">
                            <div>
                              QUALIFY Gate:{' '}
                              <span
                                className={
                                  (detail.qc_evidence.qualify_decision as { qualified?: boolean }).qualified
                                    ? 'text-emerald-400 font-bold'
                                    : 'text-rose-400 font-bold'
                                }
                              >
                                {(detail.qc_evidence.qualify_decision as { qualified?: boolean }).qualified
                                  ? 'PASSED'
                                  : 'FAILED'}
                              </span>{' '}
                              ({String(detail.qc_evidence.calibration_mode || '-')})
                            </div>
                            <div className="text-[#8b9bb4]">
                              {String((detail.qc_evidence.qualify_decision as { reason?: string }).reason || '')}
                            </div>
                          </div>
                        )}
                      {Object.entries(detail.ranking_breakdown || {}).map(([k, v]) => (
                        <div key={k}>
                          {k}: {String(v)}
                        </div>
                      ))}
                      {Object.entries(detail.frozen_hashes || {}).map(([k, v]) => (
                        <div key={k} className="text-[#8b9bb4]">
                          {k}: {String(v).slice(0, 24)}...
                        </div>
                      ))}
                    </div>
                  </section>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                    <h3 className="font-bold text-sm mb-2">13-14. Package Files &amp; Git Links</h3>
                    <div className="text-xs font-mono mb-2 text-[#8b9bb4]">
                      Branch: {detail.task.branch_name || '-'} · Commit: {detail.task.commit_sha || '-'}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {detail.package_files.map((f) => (
                        <button
                          key={f.path}
                          type="button"
                          onClick={async () => {
                            const r = await fetch(
                              `/api/candidates/${encodeURIComponent(detail.task.task_id)}/file?path=${encodeURIComponent(
                                f.path,
                              )}`,
                            );
                            if (r.ok) {
                              setFilePreview((await r.json()) as { path: string; content: string });
                            }
                          }}
                          className="px-2.5 py-1 rounded bg-[#141c2c] border border-[#233047] text-xs font-mono cursor-pointer hover:border-blue-500"
                        >
                          {f.path} ({formatBytes(f.bytes)})
                        </button>
                      ))}
                    </div>
                  </section>
                  <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
                    <h3 className="font-bold text-sm mb-2">{filePreview.path}</h3>
                    <pre className="bg-[#04070c] border border-[#233047] rounded p-3 font-mono text-[11px] max-h-64 overflow-auto">
                      {filePreview.content}
                    </pre>
                  </section>
                </div>
              </>
            )}
          </div>
        )}

        {/* TAB 3: LEARNING MEMORY & REFERENCE TASK SAMPLES */}
        {tab === 'memory' && (
          <div className="space-y-4">
            <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
              <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
                <div>
                  <h2 className="font-bold text-sm flex items-center gap-2">
                    <BookOpen className="w-4 h-4 text-emerald-400" />
                    Accepted Reference Task Samples (Local Library)
                  </h2>
                  <p className="text-xs text-[#8b9bb4] mt-0.5">
                    Bundled accepted hard tasks in <code className="font-mono text-[#c9d4e5]">exemplars/</code> automatically supply Harbor structure blueprints and promoted patterns to Design, Spec, Reference, Cases, and Verifier prompts.
                  </p>
                </div>

                <button
                  type="button"
                  onClick={handleSyncLocalSamples}
                  disabled={samplesBusy}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-[#141c2c] hover:bg-[#1b263b] border border-[#233047] text-xs font-semibold cursor-pointer disabled:opacity-50"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  {samplesBusy ? 'Syncing...' : 'Reload Local Samples'}
                </button>
              </div>

              {(statusData?.accepted_exemplars ?? []).length === 0 && (
                <div className="py-4 text-xs text-[#8b9bb4]">
                  No reference samples loaded yet. Place task directories in <code className="font-mono">exemplars/</code> and click Reload Local Samples.
                </div>
              )}

              {(statusData?.accepted_exemplars ?? []).length > 0 && (
                <div className="mt-4 overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-[#233047] text-[#8b9bb4] uppercase text-[11px]">
                        <th className="py-2 px-2">Exemplar Task</th>
                        <th className="py-2 px-2">Domain</th>
                        <th className="py-2 px-2">Format Blueprint</th>
                        <th className="py-2 px-2">Files</th>
                        <th className="py-2 px-2">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(statusData?.accepted_exemplars ?? []).map((ex) => {
                        let files: string[] = [];
                        try {
                          files = JSON.parse(ex.file_list_json || '[]') as string[];
                        } catch {
                          files = [];
                        }
                        return (
                          <tr key={ex.exemplar_id} className="border-b border-[#233047]/60 align-top">
                            <td className="py-2 px-2 font-mono font-semibold text-emerald-300">
                              {ex.task_name}
                            </td>
                            <td className="py-2 px-2 font-mono">{ex.domain}</td>
                            <td className="py-2 px-2 text-[#c9d4e5] max-w-md whitespace-pre-wrap font-mono text-[11px]">
                              {ex.format_blueprint.slice(0, 220)}
                            </td>
                            <td className="py-2 px-2">
                              <div className="flex flex-wrap gap-1">
                                {files.slice(0, 6).map((fp) => (
                                  <button
                                    key={fp}
                                    type="button"
                                    onClick={async () => {
                                      const r = await fetch(
                                        `/api/exemplars/${encodeURIComponent(ex.exemplar_id)}/file?path=${encodeURIComponent(fp)}`,
                                      );
                                      if (r.ok) {
                                        const data = (await r.json()) as { path: string; content: string };
                                        setExemplarPreview({
                                          exemplarId: ex.exemplar_id,
                                          taskName: ex.task_name,
                                          path: data.path,
                                          content: data.content,
                                        });
                                      }
                                    }}
                                    className="px-1.5 py-0.5 rounded bg-[#141c2c] border border-[#233047] font-mono text-[10px] hover:border-blue-500 cursor-pointer"
                                  >
                                    {fp}
                                  </button>
                                ))}
                              </div>
                            </td>
                            <td className="py-2 px-2">
                              {confirmDeleteExemplarId === ex.exemplar_id ? (
                                <span className="inline-flex gap-1">
                                  <button
                                    type="button"
                                    onClick={() => handleDeleteExemplar(ex.exemplar_id)}
                                    className="px-2 py-0.5 rounded bg-rose-600 text-white font-bold text-[10px] cursor-pointer"
                                  >
                                    Confirm
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setConfirmDeleteExemplarId('')}
                                    className="px-2 py-0.5 rounded bg-[#141c2c] border border-[#233047] text-[10px] cursor-pointer"
                                  >
                                    Cancel
                                  </button>
                                </span>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => setConfirmDeleteExemplarId(ex.exemplar_id)}
                                  className="px-2 py-0.5 rounded bg-[#141c2c] border border-[#233047] text-rose-300 hover:border-rose-500 text-[10px] cursor-pointer"
                                >
                                  Remove
                                </button>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {exemplarPreview && (
                <div className="mt-3 bg-[#04070c] border border-[#233047] rounded p-3">
                  <div className="flex items-center justify-between text-xs font-mono mb-2">
                    <span>
                      {exemplarPreview.taskName} / {exemplarPreview.path}
                    </span>
                    <button
                      type="button"
                      onClick={() => setExemplarPreview(null)}
                      className="text-[#8b9bb4] hover:text-white cursor-pointer"
                    >
                      Close
                    </button>
                  </div>
                  <pre className="font-mono text-[11px] max-h-56 overflow-auto">{exemplarPreview.content}</pre>
                </div>
              )}
            </section>

            <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
              <h2 className="font-bold text-sm mb-3">Symptom &rarr; Intervention &rarr; Outcome Ledger</h2>
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[#233047] text-[#8b9bb4] uppercase text-[11px]">
                    <th className="py-2 px-2">Task / Ver</th>
                    <th className="py-2 px-2">Symptom</th>
                    <th className="py-2 px-2">Intervention</th>
                    <th className="py-2 px-2">Outcome</th>
                  </tr>
                </thead>
                <tbody>
                  {(statusData?.interventions ?? []).map((iv) => (
                    <tr key={iv.intervention_id} className="border-b border-[#233047]/60">
                      <td className="py-2 px-2 font-mono">
                        {iv.task_id.slice(0, 10)} v{iv.version_from}-&gt;{iv.version_to}
                      </td>
                      <td className="py-2 px-2">{iv.symptom}</td>
                      <td className="py-2 px-2">{iv.intervention_summary}</td>
                      <td className="py-2 px-2 font-mono">{iv.outcome}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>

            <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-4">
              <h2 className="font-bold text-sm mb-3">Promoted Structural Hardening Patterns</h2>
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-[#233047] text-[#8b9bb4] uppercase text-[11px]">
                    <th className="py-2 px-2">Category</th>
                    <th className="py-2 px-2">Pattern</th>
                    <th className="py-2 px-2">Rule Prompt</th>
                    <th className="py-2 px-2">Triggered</th>
                  </tr>
                </thead>
                <tbody>
                  {(statusData?.learned_patterns ?? []).map((p) => (
                    <tr key={p.pattern_id} className="border-b border-[#233047]/60">
                      <td className="py-2 px-2 font-mono">{p.category}</td>
                      <td className="py-2 px-2">{p.pattern_description}</td>
                      <td className="py-2 px-2">{p.rule_prompt}</td>
                      <td className="py-2 px-2 font-mono">{p.times_triggered}x</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          </div>
        )}

        {/* TAB 4: MODELS & ENV SETTINGS */}
        {tab === 'settings' && (
          <section className="bg-[#0e1420] border border-[#233047] rounded-lg p-5">
            <h2 className="font-bold text-sm mb-4">OpenAI-Compatible Endpoints, Models &amp; .env Configuration</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">OPENAI_BASE_URL</label>
                <input
                  type="text"
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">OPENAI_API_KEY</label>
                <input
                  type="password"
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                  placeholder={statusData?.settings?.openai_api_key_masked || 'sk-...'}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">
                  OPENAI_API_KEYS (Comma Pool · {statusData?.settings?.api_key_pool_size ?? 0} active)
                </label>
                <input
                  type="password"
                  value={apiKeysInput}
                  onChange={(e) => setApiKeysInput(e.target.value)}
                  placeholder={(statusData?.settings?.api_key_pool_masked || []).join(', ') || 'sk-1,sk-2,...'}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">DESIGN_MODEL</label>
                <input
                  type="text"
                  value={designModel}
                  onChange={(e) => setDesignModel(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">MAIN_MODEL</label>
                <input
                  type="text"
                  value={mainModel}
                  onChange={(e) => setMainModel(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">TEST_AGENT_MODEL</label>
                <input
                  type="text"
                  value={testModel}
                  onChange={(e) => setTestModel(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">BLIND_SOLVER_MODELS</label>
                <input
                  type="text"
                  value={blindModels}
                  onChange={(e) => setBlindModels(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">PROXY_MODELS</label>
                <input
                  type="text"
                  value={proxyModels}
                  onChange={(e) => setProxyModels(e.target.value)}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase text-[#8b9bb4] mb-1">LLM_TIMEOUT_SEC</label>
                <input
                  type="number"
                  min={30}
                  max={600}
                  step={15}
                  value={llmTimeoutSec}
                  onChange={(e) => setLlmTimeoutSec(Number(e.target.value))}
                  className="w-full bg-[#141c2c] border border-[#233047] rounded px-3 py-2 text-xs font-mono"
                />
              </div>
              <div className="flex flex-col gap-2 pt-3 text-xs">
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={autoPkg} onChange={(e) => setAutoPkg(e.target.checked)} />
                  Auto Package Harbor Directory
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={autoZip} onChange={(e) => setAutoZip(e.target.checked)} />
                  Auto Create ZIP Bundles
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={autoPush} onChange={(e) => setAutoPush(e.target.checked)} />
                  Auto Git Push Qualified Branches
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer text-amber-200">
                  <input type="checkbox" checked={mockLlm} onChange={(e) => setMockLlm(e.target.checked)} />
                  Deterministic CI / Offline Mode (FACTORY_MOCK_LLM)
                </label>
              </div>
            </div>
            <div className="mt-4 flex items-center gap-3">
              <button
                type="button"
                onClick={handleSaveSettings}
                className="px-4 py-2 rounded-md bg-blue-600 hover:bg-blue-500 text-white font-semibold text-xs cursor-pointer"
              >
                Save .env Settings
              </button>
              <span className="font-mono text-xs text-[#8b9bb4]">
                {statusData?.settings?.has_openai_api_key
                  ? `API Key active (${statusData.settings.openai_api_key_masked} · pool=${statusData.settings.api_key_pool_size ?? 1})`
                  : 'OPENAI_API_KEY not configured yet'}
              </span>
            </div>
          </section>
        )}
      </main>

      {toast && (
        <div
          className={`fixed right-5 bottom-5 z-50 px-4 py-2.5 rounded-md border text-xs font-semibold shadow-lg ${
            toast.isError
              ? 'bg-[#1c1014] border-rose-500 text-rose-200'
              : 'bg-[#0e1420] border-blue-500 text-white'
          }`}
        >
          {toast.msg}
        </div>
      )}
    </div>
  );
}
