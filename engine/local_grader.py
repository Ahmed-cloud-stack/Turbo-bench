"""Cross-platform isolated local Harbor-compatible grader for CI and non-Docker hosts."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        sys.stderr.write("usage: local_grader.py <task_dir> <agent_mode> [candidate_py]\n")
        return 2

    task_dir = Path(sys.argv[1]).resolve()
    agent_mode = sys.argv[2].strip().lower()
    candidate_py = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 and sys.argv[3].strip() else None

    if not task_dir.exists():
        sys.stderr.write(f"task_dir not found: {task_dir}\n")
        return 2

    with tempfile.TemporaryDirectory(prefix="harbor_local_") as tmp:
        sandbox = Path(tmp)
        app_dir = sandbox / "app"
        tests_dir = sandbox / "tests"
        app_dir.mkdir(parents=True, exist_ok=True)
        tests_dir.mkdir(parents=True, exist_ok=True)

        env_src = task_dir / "environment"
        if (env_src / "deployed_program.py").exists():
            shutil.copy2(env_src / "deployed_program.py", app_dir / "deployed_program.py")
        if (env_src / "samples").exists():
            shutil.copytree(env_src / "samples", app_dir / "samples", dirs_exist_ok=True)

        tests_src = task_dir / "tests"
        if tests_src.exists():
            shutil.copytree(tests_src, tests_dir, dirs_exist_ok=True)

        if agent_mode == "oracle":
            ref = task_dir / "solution" / "reference.py"
            if not ref.exists():
                sys.stderr.write("solution/reference.py missing for oracle run\n")
                return 1
            shutil.copy2(ref, app_dir / "deployed_program.py")
        elif agent_mode == "nop":
            pass
        elif candidate_py and candidate_py.exists():
            shutil.copy2(candidate_py, app_dir / "deployed_program.py")

        verify_py = tests_dir / "verify.py"
        if not verify_py.exists():
            sys.stderr.write("tests/verify.py missing\n")
            return 1

        # Rewrite `/app` and `/tests` references only if verify.py used hardcoded container roots
        # and run inside sandbox cwd so Path.cwd() resolves to sandbox/app.
        src = verify_py.read_text(encoding="utf-8", errors="replace")
        patched_src = (
            src.replace('"/app/deployed_program.py"', f'"{(app_dir / "deployed_program.py").as_posix()}"')
            .replace("'/app/deployed_program.py'", f"'{(app_dir / 'deployed_program.py').as_posix()}'")
            .replace('"/app/samples"', f'"{(app_dir / "samples").as_posix()}"')
            .replace("'/app/samples'", f"'{(app_dir / 'samples').as_posix()}'")
            .replace('Path("/app")', f'Path("{app_dir.as_posix()}")')
            .replace("Path('/app')", f"Path('{app_dir.as_posix()}')")
            .replace('"/tests/', f'"{tests_dir.as_posix()}/')
            .replace("'/tests/", f"'{tests_dir.as_posix()}/")
            .replace('Path("/tests")', f'Path("{tests_dir.as_posix()}")')
            .replace("Path('/tests')", f"Path('{tests_dir.as_posix()}')")
        )
        verify_py.write_text(patched_src, encoding="utf-8")

        proc = subprocess.run(
            [sys.executable, "-B", str(verify_py)],
            cwd=str(app_dir),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
