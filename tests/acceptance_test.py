"""End-to-end automated acceptance test suite (Tests 1-6 + fail-closed preflight)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_all_tests() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="turbo_accept_"))
    print(f"[Acceptance] Isolated test root: {tmp_root}")
    env_file = tmp_root / ".env"
    db_file = tmp_root / "data" / "factory.db"
    scratch_dir = tmp_root / "scratch"
    tasks_dir = tmp_root / "tasks"
    exports_dir = tmp_root / "exports"
    exemplars_dir = tmp_root / "exemplars"
    trunc_flag = tmp_root / "trunc_once.flag"

    env_file.write_text(
        "\n".join(
            [
                "OPENAI_BASE_URL=https://token.sensenova.ai/v1",
                "OPENAI_API_KEY=sk-mock-key-one-111111",
                "OPENAI_API_KEYS=sk-mock-key-one-111111,sk-mock-key-two-222222",
                "BUILD_TEAM_MODE=parallel",
                "CONCURRENT_DESIGN_WORKERS=2",
                "CONCURRENT_BUILDERS=2",
                "CALIBRATION_WORKERS=2",
                "GENERATE_CANDIDATES=2",
                "TARGET_BATCH_SIZE=2",
                "FACTORY_MOCK_LLM=true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    os.environ["FACTORY_ENV_PATH"] = str(env_file)
    os.environ["FACTORY_DB_PATH"] = str(db_file)
    os.environ["FACTORY_SCRATCH_DIR"] = str(scratch_dir)
    os.environ["FACTORY_TASKS_DIR"] = str(tasks_dir)
    os.environ["FACTORY_EXPORTS_DIR"] = str(exports_dir)
    os.environ["FACTORY_EXEMPLARS_DIR"] = str(exemplars_dir)
    os.environ["FACTORY_MOCK_LLM"] = "1"
    os.environ["CUSTOM_GRADE_CMD"] = ""

    sys.path.insert(0, str(ROOT_DIR))
    from engine import exemplars, graders, memory_db, orchestrator

    importlib.reload(memory_db)
    importlib.reload(exemplars)
    importlib.reload(graders)
    importlib.reload(orchestrator)
    memory_db.init_db()

    # Preflight fail-closed test (without docker/harbor and without CUSTOM_GRADE_CMD)
    ok_fail, mode_fail, detail_fail = graders.preflight_check("")
    assert not ok_fail and mode_fail == "unavailable", f"Expected fail-closed preflight, got {(ok_fail, mode_fail, detail_fail)}"
    cmd_val = "python3 engine/local_grader.py {task_dir} {agent_mode}"
    os.environ["CUSTOM_GRADE_CMD"] = cmd_val
    env_file.write_text(env_file.read_text(encoding="utf-8") + f"CUSTOM_GRADE_CMD={cmd_val}\n", encoding="utf-8")
    ok_pass, mode_pass, _ = graders.preflight_check(cmd_val)
    assert ok_pass and mode_pass == "custom_grade_cmd", "Expected custom_grade_cmd preflight to pass"
    print("PASS [0] Fail-closed infra preflight verified")

    # Test 3 + Test 2 + Test 4 + Test 6 via BatchFunnelEngine with injected cases truncation once
    os.environ["FACTORY_MOCK_TRUNCATE_ONCE"] = "cases"
    os.environ["FACTORY_MOCK_TRUNCATE_FLAG"] = str(trunc_flag)

    bid = "batch_accept_001"
    now_iso = memory_db.utc_now_iso()
    conn = memory_db._get_connection()
    conn.execute(
        """
        INSERT INTO batches (
          batch_id, batch_name, domain, generate_candidates, target_qualified,
          max_revisions, concurrent_design, concurrent_builders, calibration_workers,
          perf_graders, max_runtime_sec, max_token_budget, max_cost_usd,
          repository_name, model_profile, blind_models_csv, proxy_models_csv,
          auto_package, auto_zip, auto_git_push, custom_grade_cmd,
          tokens_used, prompt_tokens, completion_tokens, estimated_cost_usd,
          status, stop_reason, elapsed_sec, started_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?)
        """,
        (
            bid,
            "Accept-Parallel",
            "Systems",
            2,
            2,
            4,
            2,
            2,
            2,
            3,
            600,
            5_000_000,
            50.0,
            "harbor-tasks",
            "sensenova-6.8",
            "sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash",
            "sensenova-6.8-flash-lite",
            1,
            1,
            0,
            cmd_val,
            now_iso,
            now_iso,
        ),
    )
    conn.commit()
    conn.close()
    batch = memory_db.get_batch(bid)
    assert batch is not None
    engine = orchestrator.BatchFunnelEngine(batch=batch)
    engine.run_funnel_batch()

    tasks = memory_db.list_batch_tasks(bid)
    assert len(tasks) == 2, f"Expected 2 candidates, got {len(tasks)}"
    qualified = [t for t in tasks if t["stage"] == "QUALIFIED"]
    assert len(qualified) >= 1, (
        f"Expected >=1 QUALIFIED task, got {[(t['task_name'], t['stage'], t.get('reject_reason'), t.get('retirement_json')) for t in tasks]}"
    )

    # Test 2 & 3 assertions: stayed on v1 (no Spec thrash), spec/ref untouched, truncation triggered & recovered cleanly
    assert trunc_flag.exists(), "Expected FACTORY_MOCK_TRUNCATE_ONCE=cases to trigger once"
    for qt in qualified:
        assert int(qt["version"]) == 1, f"Expected v1 without Spec thrash, got v{qt['version']}"
        pkg_dir = Path(str(qt["package_dir"]))
        ev_file = pkg_dir / "qc_evidence.json"
        assert ev_file.is_file(), f"Missing qc_evidence.json at {ev_file}"
        ev = json.loads(ev_file.read_text(encoding="utf-8"))
        assert ev["qualify_decision"]["qualified"] is True
        assert len(ev["oracle_runs"]) == 2 and all(r["reward"] == 1 for r in ev["oracle_runs"])
        assert len(ev["nop_runs"]) == 2 and all(r["reward"] == 0 for r in ev["nop_runs"])
        assert ev["mutant_results"]["passed"] is True and ev["mutant_results"]["total"] >= 3
        assert ev["fixture_results"]["passed"] is True and len(ev["fixture_results"]["fixtures"]) == 4
        assert ev["auditor_scores"]["alignment_passed"] is True
        assert ev["auditor_scores"]["essential_difficulty_passed"] is True
        assert ev["auditor_scores"]["ambiguity_failures"] == 0
        timings = json.loads(str(qt["step_timings_json"]))
        for k in ("spec", "ref", "defect", "cases", "verify", "stress", "oracle_p1"):
            assert k in timings, f"Missing step timer {k}"

    # Verify spec/ref/defect checkpoint isolation: re-running _build_and_verify_candidate with completed spec/ref/defect keeps hashes identical
    qt0 = qualified[0]
    v1_dir = Path(str(qt0["scratch_dir"]))
    spec_hash_before = _sha256(v1_dir / "instruction.md")
    ref_hash_before = _sha256(v1_dir / "solution" / "reference.py")
    cp_before = json.loads((v1_dir / ".checkpoint.json").read_text(encoding="utf-8"))
    # Remove only 'cases' from checkpoint to verify targeted step retry leaves spec & ref untouched (simulate --resume)
    cp_before["completed_steps"] = [s for s in cp_before["completed_steps"] if s not in {"cases", "verify", "stress"}]
    (v1_dir / ".checkpoint.json").write_text(json.dumps(cp_before), encoding="utf-8")
    memory_db.update_batch(bid, status="RUNNING")
    assert engine._build_and_verify_candidate(str(qt0["task_id"]), "builder-1", version=1)
    assert _sha256(v1_dir / "instruction.md") == spec_hash_before, "Spec changed during Cases retry!"
    assert _sha256(v1_dir / "solution" / "reference.py") == ref_hash_before, "Reference changed during Cases retry!"
    skel_verify = ROOT_DIR / "templates" / "harbor_skeleton" / "tests" / "verify.py"
    assert skel_verify.is_file(), f"Missing pre-filled verify.py template at {skel_verify}"
    assert (v1_dir / "tests" / "verify.py").read_text(encoding="utf-8") == skel_verify.read_text(encoding="utf-8"), (
        "Expected deterministic verify.py template to match pre-filled skeleton"
    )
    assert b"\r\n" not in (v1_dir / "solution" / "solve.sh").read_bytes(), "solve.sh must use LF line endings"
    assert b"\r\n" not in (v1_dir / "tests" / "test.sh").read_bytes(), "test.sh must use LF line endings"
    # Verify <think> stripping & 5-key stampede cap
    code_think, trunc_think = memory_db.extract_fenced_code("<think>long reasoning</think>\n```python\nprint(1)\n```", "python")
    assert code_think.strip() == "print(1)" and not trunc_think
    code_open, trunc_open = memory_db.extract_fenced_code("<think>cut off mid thought", "python")
    assert code_open == "" and trunc_open is True
    assert memory_db.adaptive_builder_concurrency(5) <= 2, "Expected 5-builder request to be safely capped on small pool"
    print("PASS [2,3,4] Checkpointed parallel build, targeted Cases retry/repair, deterministic verify.py, <think> handling, LF scripts, Oracle=1(x2), NOP=0(x2), Auditors, Mutations & qc_evidence.json verified")

    # Test 4 export zip verification
    bundle_zip = exports_dir / "qualified-batch-bundle.zip"
    assert bundle_zip.is_file(), "Missing qualified-batch-bundle.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        names = zf.namelist()
        assert "MANIFEST.json" in names
        assert any(n.endswith("qc_evidence.json") for n in names)

    # Test 6 assertion: activity logs show builder-2 + key#2 and NO fake role-* on key#1
    c_logs = memory_db._get_connection()
    logs = [dict(r) for r in c_logs.execute("SELECT * FROM activity_logs ORDER BY log_id DESC LIMIT 250").fetchall()]
    c_logs.close()
    messages = [str(l["message"]) for l in logs]
    assert any("builder-2" in m and "key#2" in m for m in messages), f"Missing builder-2 | key#2 in logs: {messages[:15]}"
    assert any("truncated/incomplete" in m for m in messages), "Expected truncation repair log message"
    assert not any("role-spec" in m.lower() or "role-build" in m.lower() for m in messages), "Found fake role-* label in logs"
    print("PASS [6] Sticky builder-2 | key#2 parallel logs verified (no role-* spam)")

    # Test 1 + Test 5 against live Express API server
    os.environ.pop("FACTORY_MOCK_TRUNCATE_ONCE", None)
    port = _free_port()
    srv_env = os.environ.copy()
    srv_env["PORT"] = str(port)
    srv_env["NODE_ENV"] = "production"
    tsx_bin = ROOT_DIR / "node_modules" / ".bin" / "tsx"
    srv_proc = subprocess.Popen(
        [
            str(tsx_bin),
            "-e",
            f"import app from './src/app.ts'; const s = app.listen({port}, '127.0.0.1', () => console.log('READY')); process.on('SIGTERM', () => s.close(() => process.exit(0)));",
        ],
        cwd=str(ROOT_DIR / "artifacts" / "api-server"),
        env=srv_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base_api = f"http://127.0.0.1:{port}/api"
        for _ in range(40):
            try:
                code, st = _http_json(f"{base_api}/healthz", timeout=1.0)
                if code == 200 and st.get("status") == "ok":
                    break
            except Exception:
                time.sleep(0.15)
        else:
            raise RuntimeError(f"API harness failed to start: {srv_proc.stderr.read() if srv_proc.stderr else ''}")

        # Verify preflight endpoint
        c_pf, pf = _http_json(f"{base_api}/preflight")
        assert c_pf == 200 and pf.get("ok") is True

        # Seed a learned_pattern & accepted exemplar archive (with path-traversal entry to ensure safe extraction),
        # then verify Reset (Test 1) clears tasks while preserving both learned_patterns and accepted_exemplars
        memory_db.promote_or_update_pattern(
            category="persistence-check",
            description="Preserve across operator reset",
            rule_prompt="Keep undo logs bounded.",
            symptom="test_seed",
            succeeded=True,
        )
        drive_staging = tmp_root / "drive_staging"
        drive_staging.mkdir(parents=True, exist_ok=True)
        zip_sample = drive_staging / "accepted-mvcc-task.zip"
        with zipfile.ZipFile(zip_sample, "w") as zf:
            zf.writestr(
                "accepted-mvcc-task/instruction.md",
                "# MVCC Snapshot Compactor\n## Requirements\nImplement deterministic MVCC compaction.\n## Edge Cases\nHandle savepoint rollback.\n",
            )
            zf.writestr("accepted-mvcc-task/task.toml", "[task]\nname = 'accepted-mvcc-task'\ndifficulty = 'hard'\n")
            zf.writestr("accepted-mvcc-task/solution/reference.py", "def compact(rows):\n    return list(rows)\n")
            zf.writestr("accepted-mvcc-task/tests/verify.py", "def main():\n    assert True\n")
            zf.writestr(
                "accepted-mvcc-task/qc_evidence.json",
                json.dumps(
                    {
                        "domain": "Systems",
                        "auditor_scores": {
                            "validated_clusters": [
                                "MVCC snapshot visibility",
                                "Savepoint rollback semantics",
                            ]
                        },
                    }
                ),
            )
            zf.writestr("../../evil.txt", "blocked traversal payload")

        ingest_res = exemplars.ingest_from_staging_dir(
            drive_staging,
            source="gdrive",
            drive_folder_id="1sQ0lg7m1Ifc9ja5HPz1uiD5K9AVZE8ZM",
        )
        assert ingest_res["imported_count"] == 1, f"Expected 1 imported exemplar, got {ingest_res}"
        assert not (tmp_root / "evil.txt").exists(), "Path traversal file escaped archive extraction!"
        assert (exemplars_dir / "accepted-mvcc-task" / "instruction.md").is_file()
        prompt_ctx = memory_db.get_relevant_patterns(domain="Systems")
        assert "Accepted Hard-Task Format Exemplars" in prompt_ctx and "accepted-mvcc-task" in prompt_ctx, (
            "Exemplar format context missing from prompt injection!"
        )

        c_st_before, st_before = _http_json(f"{base_api}/status")
        assert c_st_before == 200 and len(st_before["tasks"]) >= 1
        assert len(st_before["learned_patterns"]) >= 1
        assert len(st_before["accepted_exemplars"]) >= 1

        c_rst, rst_res = _http_json(f"{base_api}/autopilot/reset", method="POST", body={})
        assert c_rst == 200 and rst_res.get("tasks_remaining") == 0
        c_st_after, st_after = _http_json(f"{base_api}/status")
        assert c_st_after == 200
        assert st_after["tasks"] == [], f"Expected empty board immediately after reset, got {len(st_after['tasks'])}"
        assert len(st_after["learned_patterns"]) >= 1, "Reset wiped learned_patterns!"
        assert len(st_after["accepted_exemplars"]) >= 1, "Reset wiped accepted_exemplars!"
        print("PASS [1] Reset cleared candidate board immediately via API while preserving learned_patterns & exemplars")

        # Test 7: Local reference sample sync, path confinement & deletion
        c_sync, sync_res = _http_json(f"{base_api}/exemplars/sync", method="POST", body={})
        assert c_sync == 200 and sync_res.get("imported_count", 0) >= 1
        c_ex_list, ex_list = _http_json(f"{base_api}/exemplars")
        assert c_ex_list == 200 and len(ex_list.get("exemplars", [])) == 1
        ex_id = ex_list["exemplars"][0]["exemplar_id"]
        c_ex_file, ex_file = _http_json(f"{base_api}/exemplars/{ex_id}/file?path=instruction.md")
        assert c_ex_file == 200 and "MVCC Snapshot Compactor" in ex_file.get("content", "")
        c_ex_trav, _ = _http_json(f"{base_api}/exemplars/{ex_id}/file?path=../../etc/passwd")
        assert c_ex_trav == 403, f"Expected 403 on exemplar path traversal, got {c_ex_trav}"
        c_ex_del, ex_del = _http_json(f"{base_api}/exemplars/{ex_id}", method="DELETE")
        assert c_ex_del == 200 and ex_del.get("deleted") is True
        c_ex_after, ex_after = _http_json(f"{base_api}/exemplars")
        assert c_ex_after == 200 and ex_after.get("exemplars") == []
        print("PASS [7] Safe archive extraction, local exemplar sync, prompt injection & API confinement verified")

        # Test 8: Save IDEA_TEMPLATE & LLM_TIMEOUT_SEC via settings API and start batch with Idea Blueprint
        idea_txt = "Title / Slug: fast-mvcc-ledger\nDomain: Systems\nCore Task: Exact rational ledger with savepoint rollback."
        c_set, _ = _http_json(
            f"{base_api}/settings",
            method="POST",
            body={"IDEA_TEMPLATE": idea_txt, "LLM_TIMEOUT_SEC": 120, "PERFORMANCE_GRADERS": 3},
        )
        assert c_set == 200
        c_st_idea, st_idea = _http_json(f"{base_api}/status")
        assert c_st_idea == 200
        assert st_idea["settings"]["IDEA_TEMPLATE"] == idea_txt
        assert int(st_idea["settings"]["LLM_TIMEOUT_SEC"]) == 120
        assert int(st_idea["settings"]["PERFORMANCE_GRADERS"]) == 3

        # Verify Design agent accepts idea_template cleanly
        from engine import agents as _agents
        designed = _agents.run_design_step(domain="Systems", learned_context="", idea_template=idea_txt)
        assert "task_name" in designed and "difficulty_clusters" in designed

        # Test 5: Start batch via API with IDEA_TEMPLATE, then Stop, verify zero RUNNING worker jobs and zero orphan python funnels
        c_start, _ = _http_json(
            f"{base_api}/autopilot/start",
            method="POST",
            body={
                "GENERATE_CANDIDATES": 2,
                "TARGET_BATCH_SIZE": 2,
                "CONCURRENT_BUILDERS": 2,
                "PERFORMANCE_GRADERS": 3,
                "IDEA_TEMPLATE": idea_txt,
            },
        )
        assert c_start == 200
        time.sleep(0.6)
        c_st_run, st_run = _http_json(f"{base_api}/status")
        assert c_st_run == 200 and st_run["batch"]["idea_template"] == idea_txt
        c_stop, stop_res = _http_json(f"{base_api}/autopilot/stop", method="POST", body={})
        assert c_stop == 200 and stop_res.get("active") is False
        time.sleep(0.4)
        c_st_stop, st_stop = _http_json(f"{base_api}/status")
        assert c_st_stop == 200 and st_stop["worker"]["active"] is False
        running_jobs = [j for j in st_stop["worker"]["worker_jobs"] if j["status"] == "RUNNING"]
        assert not running_jobs, f"Ghost RUNNING jobs left after Stop: {running_jobs}"
        pgrep = subprocess.run(["pgrep", "-f", "engine\\.orchestrator"], capture_output=True, text=True, check=False)
        assert not pgrep.stdout.strip(), f"Orphan python funnel left after Stop: {pgrep.stdout}"
        print("PASS [5,8] IDEA_TEMPLATE + Fast-Hard defaults + Stop clean shutdown verified")

    finally:
        srv_proc.terminate()
        try:
            srv_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv_proc.kill()
        shutil.rmtree(tmp_root, ignore_errors=True)

    print("ALL ACCEPTANCE TESTS (1-6) PASSED")


if __name__ == "__main__":
    run_all_tests()
