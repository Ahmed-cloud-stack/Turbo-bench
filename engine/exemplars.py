"""Ingest accepted hard Harbor/Terminal-Bench tasks into exemplars/ and learned_patterns."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine import memory_db

TASK_MARKER_FILES = (
    "instruction.md",
    "task.toml",
    "solution/solve.sh",
    "tests/test.sh",
)


def sanitize_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    return slug[:64] or "accepted-task"


def _is_within_dir(base: Path, target: Path) -> bool:
    base_res = base.resolve()
    target_res = target.resolve()
    try:
        target_res.relative_to(base_res)
        return True
    except ValueError:
        return False


def safe_extract_archive(archive_path: Path, dest_dir: Path) -> bool:
    """Safely extract .zip or .tar(.gz|.tgz) archive while blocking path traversal/symlinks."""
    name = archive_path.name.lower()
    dest_dir.mkdir(parents=True, exist_ok=True)
    if name.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    # Block symlinks in zip external_attr (Unix 0xA000)
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        continue
                    rel = Path(info.filename)
                    if rel.is_absolute() or ".." in rel.parts or "__MACOSX" in rel.parts:
                        continue
                    out = dest_dir / rel
                    if not _is_within_dir(dest_dir, out):
                        continue
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, out.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
            return True
        except Exception:
            return False

    if name.endswith((".tar.gz", ".tgz", ".tar")):
        try:
            with tarfile.open(archive_path, "r:*") as tf:
                for member in tf.getmembers():
                    if member.issym() or member.islnk() or not member.isfile():
                        continue
                    rel = Path(member.name)
                    if rel.is_absolute() or ".." in rel.parts:
                        continue
                    out = dest_dir / rel
                    if not _is_within_dir(dest_dir, out):
                        continue
                    out.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is not None:
                        with src, out.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
            return True
        except Exception:
            return False
    return False


def _looks_like_task_dir(d: Path) -> bool:
    if not d.is_dir():
        return False
    score = 0
    if (d / "instruction.md").is_file():
        score += 2
    if (d / "task.toml").is_file():
        score += 1
    if (d / "tests").is_dir() or (d / "solution").is_dir() or (d / "environment").is_dir():
        score += 1
    return score >= 2


def discover_task_dirs(root_dir: Path) -> List[Path]:
    """
    Locate Harbor task roots inside an extracted/downloaded directory tree.
    Handles nested archives, multi-task folders, or single flat task folders.
    """
    # Extract any archives found inside root_dir (bounded depth 1)
    for item in list(root_dir.rglob("*")):
        if item.is_file() and item.name.lower().endswith((".zip", ".tar.gz", ".tgz", ".tar")):
            extract_target = item.parent / f"__extracted_{sanitize_slug(item.stem)}"
            if not extract_target.exists():
                safe_extract_archive(item, extract_target)

    found: List[Path] = []
    seen: set[Path] = set()

    def _walk(cur: Path) -> None:
        if cur.name.startswith(".") or cur.name == "__MACOSX":
            return
        if _looks_like_task_dir(cur):
            res = cur.resolve()
            if res not in seen:
                seen.add(res)
                found.append(cur)
            return
        for child in sorted(cur.iterdir()):
            if child.is_dir():
                _walk(child)

    _walk(root_dir)
    return found


def _infer_domain(text: str, toml_txt: str = "") -> str:
    m_cat = re.search(r'(?m)^\s*category\s*=\s*"([^"]+)"', toml_txt)
    if m_cat:
        cat = m_cat.group(1).strip().lower()
        cat_map = {
            "systems": "Systems",
            "algorithms": "Algorithms",
            "scientific-computing": "Scientific",
            "scientific": "Scientific",
            "data": "Data",
            "security": "Security",
            "web": "Web",
        }
        if cat in cat_map:
            return cat_map[cat]
    low = text.lower()
    if any(k in low for k in ("acl", "capability", "taint", "cipher", "auth", "policy", "rbac", "hmac")):
        return "Security"
    if any(k in low for k in ("mvcc", "raft", "wal", "scheduler", "lock", "transaction", "savepoint", "kernel")):
        return "Systems"
    if any(k in low for k in ("graph", "dag", "constraint", "interval", "dp", "shortest", "symbolic")):
        return "Algorithms"
    if any(k in low for k in ("matrix", "tensor", "conservation", "integrator", "physics", "unit", "likelihood")):
        return "Scientific"
    if any(k in low for k in ("columnar", "parquet", "sql", "join", "rollup", "compaction", "ledger", "rdb")):
        return "Data"
    if any(k in low for k in ("http", "webhook", "router", "rate-limit", "middleware", "ast")):
        return "Web"
    return "Systems"


def _extract_clusters(instruction_md: str, qc_evidence: Dict[str, Any]) -> List[str]:
    clusters = qc_evidence.get("auditor_scores", {}).get("validated_clusters")
    if isinstance(clusters, list) and len(clusters) >= 2:
        return [str(c) for c in clusters[:6]]
    headings = [
        line.lstrip("# ").strip()
        for line in instruction_md.splitlines()
        if line.startswith("#") and len(line.lstrip("# ").strip()) >= 4
    ]
    return headings[:5] or [
        "Accepted Harbor layout",
        "Deterministic exact verification",
        "Non-trivial algorithmic edge cases",
    ]


def ingest_task_dir(
    task_dir: Path,
    *,
    source: str = "reference-sample",
    drive_folder_id: str = "",
    drive_file_id: str = "",
) -> Dict[str, Any]:
    raw_name = task_dir.name
    if raw_name.startswith("__extracted_"):
        raw_name = raw_name[len("__extracted_") :]
    if re.fullmatch(r"v\d+", raw_name) and task_dir.parent.name:
        raw_name = task_dir.parent.name
    task_name = sanitize_slug(raw_name)

    dest_dir = (memory_db.EXEMPLARS_ROOT / task_name).resolve()
    if not _is_within_dir(memory_db.EXEMPLARS_ROOT, dest_dir):
        raise ValueError(f"Unsafe exemplar path: {task_name}")
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    if task_dir.resolve() != dest_dir:
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(
            task_dir,
            dest_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "__extracted_*"),
        )

    rel_files = sorted(
        p.relative_to(dest_dir).as_posix()
        for p in dest_dir.rglob("*")
        if p.is_file()
    )

    inst_path = dest_dir / "instruction.md"
    instruction_md = inst_path.read_text(encoding="utf-8", errors="replace") if inst_path.is_file() else ""
    toml_path = dest_dir / "task.toml"
    toml_txt = toml_path.read_text(encoding="utf-8", errors="replace") if toml_path.is_file() else ""

    qc_evidence: Dict[str, Any] = {}
    qc_path = dest_dir / "qc_evidence.json"
    if qc_path.is_file():
        try:
            qc_evidence = json.loads(qc_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            qc_evidence = {}

    domain = str(qc_evidence.get("domain") or _infer_domain(task_name + "\n" + instruction_md, toml_txt))
    clusters = _extract_clusters(instruction_md, qc_evidence)

    headings = [line.strip() for line in instruction_md.splitlines() if line.startswith("#")][:8]
    test_files = [f for f in rel_files if f.startswith("tests/")]
    sol_files = [f for f in rel_files if f.startswith("solution/")]
    env_files = [f for f in rel_files if f.startswith("environment/")]

    blueprint_lines = [
        f"Files ({len(rel_files)}): {', '.join(rel_files[:18])}",
        f"Structure: env={env_files[:4]} | sol={sol_files[:4]} | tests={test_files[:6]}",
        f"Instruction headings: {' | '.join(headings) or 'standard Harbor sections'}",
    ]
    if toml_txt:
        blueprint_lines.append("task.toml:\n" + "\n".join(toml_txt.splitlines()[:14]))
    blueprint = "\n".join(blueprint_lines)

    row = memory_db.upsert_accepted_exemplar(
        task_name=task_name,
        domain=domain,
        source=source,
        drive_folder_id=drive_folder_id,
        drive_file_id=drive_file_id,
        local_dir=str(dest_dir),
        instruction_excerpt=instruction_md[:2400],
        format_blueprint=blueprint[:3200],
        difficulty_clusters=clusters,
        file_list=rel_files,
    )

    # Promote structural pattern into outcome-weighted memory so Spec/Ref/Verify converge faster
    memory_db.promote_or_update_pattern(
        category="exemplar_format",
        description=f"Accepted reference task `{task_name}` ({domain}) with layout {', '.join(rel_files[:6])}",
        rule_prompt=(
            f"Follow reference sample `{task_name}` ({domain}): preserve Harbor skeleton "
            f"({', '.join(sol_files[:2] + test_files[:3])}), headings ({', '.join(headings[:4])}), "
            f"and difficulty clusters ({', '.join(clusters[:3])})."
        ),
        symptom=f"exemplar_{task_name}",
        succeeded=True,
    )
    return row


def ingest_from_staging_dir(
    staging_dir: Path,
    *,
    source: str = "gdrive",
    drive_folder_id: str = "",
) -> Dict[str, Any]:
    memory_db.init_db()
    task_dirs = discover_task_dirs(staging_dir)
    imported: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for td in task_dirs:
        try:
            row = ingest_task_dir(td, source=source, drive_folder_id=drive_folder_id)
            imported.append(row)
        except Exception as exc:
            skipped.append(f"{td.name}: {exc}")

    # Fallback: if folder only contained markdown/python files (not full Harbor dirs), ingest folder as an exemplar blueprint
    if not imported:
        loose_files = [p for p in sorted(staging_dir.rglob("*")) if p.is_file() and not p.name.startswith(".")]
        if loose_files:
            md_files = [p for p in loose_files if p.suffix.lower() in (".md", ".txt")]
            excerpt = md_files[0].read_text(encoding="utf-8", errors="replace")[:2400] if md_files else ""
            rel = [p.relative_to(staging_dir).as_posix() for p in loose_files[:30]]
            folder_slug = sanitize_slug(f"drive-{drive_folder_id[:10]}" if drive_folder_id else staging_dir.name)
            dest_dir = (memory_db.EXEMPLARS_ROOT / folder_slug).resolve()
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            shutil.copytree(staging_dir, dest_dir)
            row = memory_db.upsert_accepted_exemplar(
                task_name=folder_slug,
                domain=_infer_domain(excerpt),
                source=source,
                drive_folder_id=drive_folder_id,
                local_dir=str(dest_dir),
                instruction_excerpt=excerpt,
                format_blueprint=f"Files ({len(rel)}): {', '.join(rel[:20])}",
                difficulty_clusters=_extract_clusters(excerpt, {}),
                file_list=rel,
            )
            imported.append(row)

    return {
        "imported_count": len(imported),
        "imported": imported,
        "skipped": skipped,
    }


def sync_local_exemplars(source: str = "reference-sample") -> Dict[str, Any]:
    """Scan memory_db.EXEMPLARS_ROOT and upsert all local reference tasks into SQLite."""
    memory_db.init_db()
    root = memory_db.EXEMPLARS_ROOT
    if not root.exists():
        return {"imported_count": 0, "imported": [], "skipped": []}
    task_dirs = discover_task_dirs(root)
    imported: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for td in task_dirs:
        try:
            row = ingest_task_dir(td, source=source)
            imported.append(row)
        except Exception as exc:
            skipped.append(f"{td.name}: {exc}")
    return {
        "imported_count": len(imported),
        "imported": imported,
        "skipped": skipped,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest accepted reference tasks into factory exemplars")
    parser.add_argument("--ingest-dir", default="")
    parser.add_argument("--sync-local", action="store_true")
    parser.add_argument("--folder-id", default="")
    parser.add_argument("--source", default="reference-sample")
    args = parser.parse_args()
    if args.sync_local:
        result = sync_local_exemplars(source=args.source)
    elif args.ingest_dir:
        result = ingest_from_staging_dir(
            Path(args.ingest_dir),
            source=args.source,
            drive_folder_id=args.folder_id,
        )
    else:
        raise SystemExit("Provide --sync-local or --ingest-dir")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
