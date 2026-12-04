"""FastAPI 24/7 Autopilot Harbor Task-Creator Factory Control Room (http://localhost:8000)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv, set_key
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

import memory_db
import orchestrator

ENV_PATH = Path(os.environ.get("FACTORY_ENV_PATH", ".env")).resolve()
TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "index.html"
DATA_ROOT = Path(os.environ.get("FACTORY_DB_PATH", "factory.db")).resolve().parent

if ENV_PATH.exists():
    load_dotenv(ENV_PATH, override=False)


class SettingsPayload(BaseModel):
    OPENAI_BASE_URL: str = Field(default="https://api.openai.com/v1")
    OPENAI_API_KEY: str = Field(default="")
    MODEL_PROFILE: str = Field(default="gpt-4o-frontier")
    DESIGN_MODEL: str = Field(default="gpt-4o")
    MAIN_MODEL: str = Field(default="gpt-4o")
    TEST_AGENT_MODEL: str = Field(default="gpt-4o")
    BLIND_SOLVER_MODELS: str = Field(default="gpt-4o,gpt-4o-mini,o3-mini,gpt-4.1,gpt-4o")
    PROXY_MODELS: str = Field(default="gpt-4o-mini,o3-mini")
    TARGET_DOMAIN: str = Field(default="Mixed")
    GENERATE_CANDIDATES: int = Field(default=20, ge=1, le=200)
    TARGET_BATCH_SIZE: int = Field(default=3, ge=1, le=100)
    MAX_REVISIONS_PER_TASK: int = Field(default=10, ge=1, le=25)
    CONCURRENT_DESIGN_WORKERS: int = Field(default=4, ge=1, le=16)
    CONCURRENT_BUILDERS: int = Field(default=2, ge=1, le=12)
    CALIBRATION_WORKERS: int = Field(default=3, ge=1, le=12)
    PERFORMANCE_GRADERS: int = Field(default=1, ge=1, le=4)
    MAX_RUNTIME_HOURS: float = Field(default=24.0, ge=0.1, le=720.0)
    MAX_TOKEN_BUDGET: int = Field(default=5000000, ge=10000, le=500000000)
    MAX_COST_USD: float = Field(default=50.0, ge=0.5, le=10000.0)
    REPOSITORY_NAME: str = Field(default="harbor-tasks")
    AUTO_PACKAGE: bool = Field(default=True)
    AUTO_ZIP: bool = Field(default=True)
    AUTO_GIT_PUSH: bool = Field(default=False)
    CUSTOM_GRADE_CMD: str = Field(default="")


class BatchStartPayload(BaseModel):
    batch_name: str = Field(default="")
    TARGET_DOMAIN: Optional[str] = None
    GENERATE_CANDIDATES: Optional[int] = None
    TARGET_BATCH_SIZE: Optional[int] = None
    MAX_REVISIONS_PER_TASK: Optional[int] = None
    CONCURRENT_DESIGN_WORKERS: Optional[int] = None
    CONCURRENT_BUILDERS: Optional[int] = None
    CALIBRATION_WORKERS: Optional[int] = None
    PERFORMANCE_GRADERS: Optional[int] = None
    MAX_RUNTIME_HOURS: Optional[float] = None
    MAX_TOKEN_BUDGET: Optional[int] = None
    MAX_COST_USD: Optional[float] = None
    REPOSITORY_NAME: Optional[str] = None
    MODEL_PROFILE: Optional[str] = None
    CUSTOM_GRADE_CMD: Optional[str] = None
    AUTO_PACKAGE: Optional[bool] = None
    AUTO_ZIP: Optional[bool] = None
    AUTO_GIT_PUSH: Optional[bool] = None


def _mask_secret(value: str) -> str:
    clean = value.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "••••••••"
    return f"{clean[:4]}••••{clean[-4:]}"


def _clean_env_value(value: str) -> str:
    return value.replace("\r", "").replace("\n", "").strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)).strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)).strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "true" if default else "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _read_settings() -> Dict[str, Any]:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=True)
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    return {
        "OPENAI_BASE_URL": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
        "has_openai_api_key": bool(openai_key),
        "openai_api_key_masked": _mask_secret(openai_key),
        "MODEL_PROFILE": os.environ.get("MODEL_PROFILE", "gpt-4o-frontier").strip(),
        "DESIGN_MODEL": os.environ.get("DESIGN_MODEL", "gpt-4o").strip(),
        "MAIN_MODEL": os.environ.get("MAIN_MODEL", "gpt-4o").strip(),
        "TEST_AGENT_MODEL": os.environ.get("TEST_AGENT_MODEL", "gpt-4o").strip(),
        "BLIND_SOLVER_MODELS": os.environ.get(
            "BLIND_SOLVER_MODELS", "gpt-4o,gpt-4o-mini,o3-mini,gpt-4.1,gpt-4o"
        ).strip(),
        "PROXY_MODELS": os.environ.get("PROXY_MODELS", "gpt-4o-mini,o3-mini").strip(),
        "TARGET_DOMAIN": os.environ.get("TARGET_DOMAIN", "Mixed").strip(),
        "GENERATE_CANDIDATES": max(1, _env_int("GENERATE_CANDIDATES", 20)),
        "TARGET_BATCH_SIZE": max(1, _env_int("TARGET_BATCH_SIZE", 3)),
        "MAX_REVISIONS_PER_TASK": max(1, _env_int("MAX_REVISIONS_PER_TASK", 10)),
        "CONCURRENT_DESIGN_WORKERS": max(1, _env_int("CONCURRENT_DESIGN_WORKERS", 4)),
        "CONCURRENT_BUILDERS": max(1, _env_int("CONCURRENT_BUILDERS", 2)),
        "CALIBRATION_WORKERS": max(1, _env_int("CALIBRATION_WORKERS", 3)),
        "PERFORMANCE_GRADERS": max(1, _env_int("PERFORMANCE_GRADERS", 1)),
        "MAX_RUNTIME_HOURS": max(0.1, _env_float("MAX_RUNTIME_HOURS", 24.0)),
        "MAX_TOKEN_BUDGET": max(10000, _env_int("MAX_TOKEN_BUDGET", 5000000)),
        "MAX_COST_USD": max(0.5, _env_float("MAX_COST_USD", 50.0)),
        "REPOSITORY_NAME": os.environ.get("REPOSITORY_NAME", "harbor-tasks").strip(),
        "AUTO_PACKAGE": _env_bool("AUTO_PACKAGE", True),
        "AUTO_ZIP": _env_bool("AUTO_ZIP", True),
        "AUTO_GIT_PUSH": _env_bool("AUTO_GIT_PUSH", False),
        "CUSTOM_GRADE_CMD": os.environ.get("CUSTOM_GRADE_CMD", "").strip(),
    }


def _save_env_updates(updates: Dict[str, str]) -> None:
    if not ENV_PATH.exists():
        ENV_PATH.write_text("", encoding="utf-8")
    for k, v in updates.items():
        set_key(str(ENV_PATH), k, v)
        os.environ[k] = v


def _save_settings(payload: SettingsPayload) -> Dict[str, Any]:
    updates: Dict[str, str] = {
        "OPENAI_BASE_URL": _clean_env_value(payload.OPENAI_BASE_URL) or "https://api.openai.com/v1",
        "MODEL_PROFILE": _clean_env_value(payload.MODEL_PROFILE) or "gpt-4o-frontier",
        "DESIGN_MODEL": _clean_env_value(payload.DESIGN_MODEL) or "gpt-4o",
        "MAIN_MODEL": _clean_env_value(payload.MAIN_MODEL) or "gpt-4o",
        "TEST_AGENT_MODEL": _clean_env_value(payload.TEST_AGENT_MODEL) or "gpt-4o",
        "BLIND_SOLVER_MODELS": _clean_env_value(payload.BLIND_SOLVER_MODELS)
        or "gpt-4o,gpt-4o-mini,o3-mini,gpt-4.1,gpt-4o",
        "PROXY_MODELS": _clean_env_value(payload.PROXY_MODELS) or "gpt-4o-mini,o3-mini",
        "TARGET_DOMAIN": _clean_env_value(payload.TARGET_DOMAIN) or "Mixed",
        "GENERATE_CANDIDATES": str(payload.GENERATE_CANDIDATES),
        "TARGET_BATCH_SIZE": str(payload.TARGET_BATCH_SIZE),
        "MAX_REVISIONS_PER_TASK": str(payload.MAX_REVISIONS_PER_TASK),
        "CONCURRENT_DESIGN_WORKERS": str(payload.CONCURRENT_DESIGN_WORKERS),
        "CONCURRENT_BUILDERS": str(payload.CONCURRENT_BUILDERS),
        "CALIBRATION_WORKERS": str(payload.CALIBRATION_WORKERS),
        "PERFORMANCE_GRADERS": str(payload.PERFORMANCE_GRADERS),
        "MAX_RUNTIME_HOURS": str(payload.MAX_RUNTIME_HOURS),
        "MAX_TOKEN_BUDGET": str(payload.MAX_TOKEN_BUDGET),
        "MAX_COST_USD": str(payload.MAX_COST_USD),
        "REPOSITORY_NAME": _clean_env_value(payload.REPOSITORY_NAME) or "harbor-tasks",
        "AUTO_PACKAGE": "true" if payload.AUTO_PACKAGE else "false",
        "AUTO_ZIP": "true" if payload.AUTO_ZIP else "false",
        "AUTO_GIT_PUSH": "true" if payload.AUTO_GIT_PUSH else "false",
        "CUSTOM_GRADE_CMD": _clean_env_value(payload.CUSTOM_GRADE_CMD),
    }

    raw_key = _clean_env_value(payload.OPENAI_API_KEY)
    if raw_key and "••••" not in raw_key:
        updates["OPENAI_API_KEY"] = raw_key

    _save_env_updates(updates)
    memory_db.log_activity("Updated .env Autopilot configuration from Control Room UI.", level="INFO")
    return _read_settings()


def _docker_prune_containers() -> str:
    try:
        proc = subprocess.run(
            ["docker", "container", "prune", "-f"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode == 0:
            return memory_db.utc_now_iso()
    except Exception:
        pass
    return ""


class AutopilotController:
    """Controller-Coordinated Batch Funnel Worker Manager."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.active: bool = False
        self.mode: str = "IDLE"
        self.status_label: str = "IDLE"
        self.current_batch_id: str = ""
        self.current_task_id: str = ""
        self.current_step: int = 0
        self.current_action: str = "Idle — configure batch parameters and click Start 24/7 Autopilot."
        self.last_error: str = ""
        self.last_prune_at: str = ""

    def is_running(self) -> bool:
        with self._lock:
            return self.active and not self._stop_event.is_set()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            jobs = memory_db.list_worker_jobs(batch_id=self.current_batch_id, limit=60)
            active_jobs = [j for j in jobs if j["status"] == "RUNNING"]
            pool_counts = {
                "design": sum(1 for j in active_jobs if j["worker_pool"] == "design"),
                "builder": sum(1 for j in active_jobs if j["worker_pool"] == "builder"),
                "calibration": sum(1 for j in active_jobs if j["worker_pool"] == "calibration"),
            }
            return {
                "active": self.active,
                "mode": self.mode,
                "status_label": self.status_label,
                "current_batch_id": self.current_batch_id,
                "current_task_id": self.current_task_id,
                "current_step": self.current_step,
                "current_action": self.current_action,
                "last_error": self.last_error,
                "last_prune_at": self.last_prune_at,
                "active_worker_count": len(active_jobs),
                "pool_counts": pool_counts,
                "worker_jobs": jobs[:30],
            }

    def start_batch(
        self,
        *,
        launch_cfg: Optional[BatchStartPayload] = None,
        single_task: bool = False,
        resume_batch_id: str = "",
    ) -> Dict[str, Any]:
        if not os.environ.get("OPENAI_API_KEY", "").strip():
            raise HTTPException(
                status_code=400,
                detail="Configure OPENAI_API_KEY in Settings (.env) before starting Autopilot.",
            )

        with self._lock:
            if self.active and self._thread and self._thread.is_alive():
                return self.get_status()

            settings = _read_settings()
            if launch_cfg is not None:
                env_patch: Dict[str, str] = {}
                for field_name in (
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
                ):
                    val = getattr(launch_cfg, field_name)
                    if val is not None:
                        env_patch[field_name] = str(val)
                for bfield in ("AUTO_PACKAGE", "AUTO_ZIP", "AUTO_GIT_PUSH"):
                    bval = getattr(launch_cfg, bfield)
                    if bval is not None:
                        env_patch[bfield] = "true" if bval else "false"
                if env_patch:
                    _save_env_updates(env_patch)
                    settings = _read_settings()

            is_resume = bool(resume_batch_id)
            if is_resume:
                batch = memory_db.get_batch(resume_batch_id)
                if not batch:
                    raise HTTPException(status_code=404, detail="Batch not found for resumption.")
                memory_db.update_batch(resume_batch_id, status="RUNNING", stop_reason="")
                batch = memory_db.get_batch(resume_batch_id)
            else:
                batch = memory_db.create_batch(
                    {
                        "batch_name": (launch_cfg.batch_name if launch_cfg and launch_cfg.batch_name else ""),
                        "domain": settings["TARGET_DOMAIN"],
                        "generate_candidates": 1 if single_task else settings["GENERATE_CANDIDATES"],
                        "target_qualified": 1 if single_task else settings["TARGET_BATCH_SIZE"],
                        "max_revisions": settings["MAX_REVISIONS_PER_TASK"],
                        "concurrent_design": 1 if single_task else settings["CONCURRENT_DESIGN_WORKERS"],
                        "concurrent_builders": 1 if single_task else settings["CONCURRENT_BUILDERS"],
                        "calibration_workers": 1 if single_task else settings["CALIBRATION_WORKERS"],
                        "perf_graders": settings["PERFORMANCE_GRADERS"],
                        "max_runtime_sec": int(float(settings["MAX_RUNTIME_HOURS"]) * 3600),
                        "max_token_budget": settings["MAX_TOKEN_BUDGET"],
                        "max_cost_usd": settings["MAX_COST_USD"],
                        "repository_name": settings["REPOSITORY_NAME"],
                        "model_profile": settings["MODEL_PROFILE"],
                        "blind_models_csv": settings["BLIND_SOLVER_MODELS"],
                        "proxy_models_csv": settings["PROXY_MODELS"],
                        "auto_package": settings["AUTO_PACKAGE"],
                        "auto_zip": settings["AUTO_ZIP"],
                        "auto_git_push": settings["AUTO_GIT_PUSH"],
                        "custom_grade_cmd": settings["CUSTOM_GRADE_CMD"],
                    }
                )

            assert batch is not None
            self._stop_event.clear()
            self.active = True
            self.mode = "SINGLE" if single_task else "FUNNEL_BATCH"
            self.current_batch_id = batch["batch_id"]
            self.status_label = f"RUNNING ({batch['batch_name']})"
            self.current_step = 1
            self.last_error = ""
            self.current_action = (
                f"{'Resuming' if is_resume else 'Launching'} batch {batch['batch_name']} "
                f"({batch['generate_candidates']} candidates -> target {batch['target_qualified']} qualified)..."
            )
            self._thread = threading.Thread(
                target=self._run_worker,
                args=(batch, is_resume),
                name="funnel-controller-worker",
                daemon=True,
            )
            self._thread.start()
            return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            was_active = self.active
            bid = self.current_batch_id
            self.active = False
            self.mode = "IDLE"
            self._stop_event.set()
            self.status_label = "STOPPED"
            self.current_action = "Stopped by operator — batch state preserved in SQLite WAL."
            if bid:
                memory_db.update_batch(bid, status="PAUSED", stop_reason="Paused by operator")
            if was_active:
                memory_db.log_activity("Autopilot paused by operator.", batch_id=bid, level="WARN")
            return self.get_status()

    def _on_progress(self, task_id: str, step: int, action: str, label: str) -> None:
        with self._lock:
            self.current_task_id = task_id
            self.current_step = step
            self.current_action = action
            self.status_label = label

    def _run_worker(self, batch: Dict[str, Any], is_resume: bool) -> None:
        bid = batch["batch_id"]
        try:
            engine = orchestrator.BatchFunnelEngine(
                batch=batch,
                should_continue=self.is_running,
                progress_cb=self._on_progress,
            )
            engine.run_funnel_batch(resume=is_resume)
            fresh = memory_db.get_batch(bid) or batch
            with self._lock:
                self.active = False
                self.mode = "IDLE"
                self.status_label = fresh.get("status", "COMPLETED")
                self.current_action = fresh.get("stop_reason") or "Batch finished cleanly."
        except Exception as exc:
            err = f"Controller error: {exc}"
            memory_db.update_batch(bid, status="PAUSED", stop_reason=err[:400])
            memory_db.log_activity(err, batch_id=bid, level="ERROR")
            with self._lock:
                self.active = False
                self.mode = "IDLE"
                self.last_error = err
                self.status_label = "ERROR"
                self.current_action = err
        finally:
            pruned = _docker_prune_containers()
            if pruned:
                with self._lock:
                    self.last_prune_at = pruned


controller = AutopilotController()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    memory_db.init_db()
    recovered = memory_db.recover_interrupted_state()
    if recovered:
        controller.current_batch_id = recovered["batch_id"]
        controller.status_label = "PAUSED (CRASH-RECOVERABLE)"
        controller.current_action = f"Recovered paused batch {recovered['batch_name']} from SQLite WAL — click Resume Batch."
        memory_db.log_activity(
            f"Recovered interrupted batch `{recovered['batch_name']}` cleanly after restart.",
            batch_id=recovered["batch_id"],
            level="WARN",
        )
    yield
    controller.stop()


app = FastAPI(
    title="24/7 Autopilot Harbor Benchmark Factory",
    version="3.0.0",
    lifespan=lifespan,
)


@app.get("/", response_class=HTMLResponse)
def index_page() -> HTMLResponse:
    if not TEMPLATE_PATH.exists():
        raise HTTPException(status_code=500, detail="Control Room template missing.")
    return HTMLResponse(content=TEMPLATE_PATH.read_text(encoding="utf-8"))


@app.get("/api/status")
@app.get("/api/state")
def get_status_payload(batch_id: str = "") -> Dict[str, Any]:
    settings = _read_settings()
    worker = controller.get_status()

    selected_batch = (
        memory_db.get_batch(batch_id)
        if batch_id
        else (
            memory_db.get_batch(worker["current_batch_id"])
            if worker["current_batch_id"]
            else memory_db.get_latest_batch()
        )
    )
    active_bid = selected_batch["batch_id"] if selected_batch else ""

    stats = memory_db.get_factory_stats(batch_id=active_bid or None)
    tasks = memory_db.list_tasks(batch_id=active_bid or None, limit=300)

    active_task = None
    if worker["current_task_id"]:
        active_task = memory_db.get_task(worker["current_task_id"])
    if not active_task and tasks:
        active_task = memory_db.get_task(tasks[0]["task_id"])

    blind_scoreboard = (
        memory_db.get_blind_scoreboard(active_task["task_id"], int(active_task["version"]))
        if active_task
        else []
    )

    disk_bytes = memory_db.get_disk_usage_bytes(
        [DATA_ROOT, orchestrator.SCRATCH_ROOT, orchestrator.TASKS_ROOT, orchestrator.EXPORTS_ROOT]
    )

    return {
        "batch": selected_batch,
        "batches": memory_db.list_batches(limit=15),
        "worker": worker,
        "disk_usage_bytes": disk_bytes,
        "stats": {
            **stats,
            "target_batch_size": (
                int(selected_batch["target_qualified"]) if selected_batch else settings["TARGET_BATCH_SIZE"]
            ),
        },
        "settings": settings,
        "steps_catalog": orchestrator.STEPS_CATALOG,
        "active_task": active_task,
        "blind_scoreboard": blind_scoreboard,
        "activity_logs": memory_db.list_activity_logs(limit=150),
        "tasks": tasks,
        "diagnostics": memory_db.list_diagnostics(limit=80),
        "interventions": memory_db.list_interventions(limit=60),
        "learned_patterns": memory_db.list_learned_patterns(limit=80),
    }


def _build_candidate_detail(task_id: str) -> Dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
        raise HTTPException(status_code=400, detail="Invalid task_id format.")
    task = memory_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    version = int(task["version"])

    def _safe_json(raw: Any, default: Any) -> Any:
        try:
            return json.loads(raw) if isinstance(raw, str) and raw else default
        except Exception:
            return default

    runs = memory_db.list_solver_runs(task_id=task_id, limit=120)
    oracle_run = next((r for r in runs if r["version"] == version and r["slot"] == "oracle"), None)
    nop_run = next((r for r in runs if r["version"] == version and r["slot"] == "nop"), None)
    critic_runs = [r for r in runs if r["version"] == version and str(r["slot"]).startswith("critic-")]

    return {
        "task": task,
        "steps_catalog": orchestrator.STEPS_CATALOG,
        "worker_tree": memory_db.list_worker_jobs(task_id=task_id, limit=50),
        "console_logs": memory_db.list_activity_logs(task_id=task_id, limit=120),
        "oracle_run": oracle_run,
        "nop_run": nop_run,
        "blind_scoreboard": memory_db.get_blind_scoreboard(task_id, version),
        "critic_runs": critic_runs,
        "proxy_results": _safe_json(task.get("proxy_results_json"), []),
        "mutation_results": _safe_json(task.get("mutation_results_json"), []),
        "hardening_history": _safe_json(task.get("hardening_history_json"), []),
        "frozen_hashes": _safe_json(task.get("frozen_hashes_json"), {}),
        "ranking_breakdown": _safe_json(task.get("ranking_breakdown_json"), {}),
        "retirement_dossier": _safe_json(task.get("retirement_json"), {}),
        "package_files": _safe_json(task.get("package_files_json"), []),
        "audit_report": _safe_json(task.get("audit_report_json"), {}),
        "runs": runs,
        "diagnostics": memory_db.list_diagnostics(task_id=task_id, limit=60),
        "interventions": memory_db.list_interventions(task_id=task_id, limit=40),
    }


@app.get("/api/candidates/{task_id}")
@app.get("/api/tasks/{task_id}")
def get_candidate_detail(task_id: str) -> Dict[str, Any]:
    return _build_candidate_detail(task_id)


@app.get("/api/candidates/{task_id}/file")
def read_candidate_package_file(task_id: str, path: str = Query(...)) -> Dict[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
        raise HTTPException(status_code=400, detail="Invalid task_id format.")
    task = memory_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    pkg_dir = orchestrator.TASKS_ROOT / task["task_name"]
    if not pkg_dir.exists():
        pkg_dir = Path(task.get("package_dir") or "")
    if not pkg_dir.exists():
        raise HTTPException(status_code=404, detail="Package directory not available on disk.")
    target = (pkg_dir / path).resolve()
    if not str(target).startswith(str(pkg_dir.resolve())) or not target.is_file():
        raise HTTPException(status_code=403, detail="Invalid or missing package file path.")
    return {"path": path, "content": target.read_text(encoding="utf-8", errors="replace")[:120_000]}


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return _read_settings()


@app.post("/api/settings")
def update_settings(payload: SettingsPayload) -> Dict[str, Any]:
    saved = _save_settings(payload)
    return {"saved": True, "settings": saved}


@app.post("/api/autopilot/start")
def start_autopilot(payload: Optional[BatchStartPayload] = None) -> Dict[str, Any]:
    return controller.start_batch(launch_cfg=payload, single_task=False)


@app.post("/api/autopilot/resume")
def resume_autopilot(batch_id: str = "") -> Dict[str, Any]:
    bid = batch_id.strip()
    if not bid:
        latest = memory_db.get_latest_batch()
        if not latest:
            raise HTTPException(status_code=404, detail="No batch exists to resume.")
        bid = latest["batch_id"]
    return controller.start_batch(resume_batch_id=bid)


@app.post("/api/autopilot/run-one")
def run_single_task(payload: Optional[BatchStartPayload] = None) -> Dict[str, Any]:
    return controller.start_batch(launch_cfg=payload, single_task=True)


@app.post("/api/autopilot/stop")
@app.post("/api/autopilot/pause")
def stop_autopilot() -> Dict[str, Any]:
    return controller.stop()


@app.get("/api/export")
def download_verified_bundle(batch_id: str = "") -> FileResponse:
    try:
        zip_path = orchestrator.export_all_verified_zip(batch_id=batch_id.strip() or None)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path=str(zip_path), media_type="application/zip", filename=zip_path.name)


@app.get("/api/tasks/{task_id}/export")
def download_single_task_zip(task_id: str) -> FileResponse:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", task_id):
        raise HTTPException(status_code=400, detail="Invalid task_id format.")
    task = memory_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    pkg_dir = orchestrator.TASKS_ROOT / task["task_name"]
    if not pkg_dir.exists():
        pkg_dir = Path(task.get("package_dir") or "")
    if not pkg_dir.exists():
        raise HTTPException(status_code=404, detail="Task package files not found on disk.")
    zip_path, _tgz = orchestrator.export_task_archives(
        pkg_dir, task["task_name"], int(task["version"])
    )
    return FileResponse(path=str(zip_path), media_type="application/zip", filename=zip_path.name)
