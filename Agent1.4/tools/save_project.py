#!/usr/bin/env python3
"""Snapshot the Agent 1 tree after every real update.

Writes:
  <saves>/Agent1.<ver>-<stamp>CT/Agent1.4/   (full tree, consistent sqlite)
  <saves>/Agent1.<ver>-<stamp>CT/SAVE.txt
  <saves>/CURRENT.txt
  <artifacts>/Agent1.<ver>-<stamp>CT.zip
  <workspace>/public/Agent1.4.zip            (desk SAVE control)

Never copies API keys, locks, pyc, or WAL crumbs. Paper book is vacuumed
into a single sqlite file so a close-window restore is one folder.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".git"}
SKIP_FILE_NAMES = {"agent.lock"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".sqlite-wal", ".sqlite-shm"}
TREE_NAME = "Agent1.4"
PUBLIC_ZIP = "Agent1.4.zip"


def _saves_dir() -> Path:
    env = os.environ.get("AGENT1_SAVES")
    if env:
        return Path(env)
    ws = Path("/workspace/saves")
    if ws.is_dir() or Path("/workspace").is_dir():
        ws.mkdir(parents=True, exist_ok=True)
        return ws
    d = ROOT.parent / "saves"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _artifacts_dir() -> Path:
    env = os.environ.get("AGENT1_ARTIFACTS")
    if env:
        return Path(env)
    ws = Path("/workspace/artifacts")
    if ws.is_dir() or Path("/workspace").is_dir():
        ws.mkdir(parents=True, exist_ok=True)
        return ws
    d = ROOT.parent / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _public_zip_path() -> Path:
    env = os.environ.get("AGENT1_PUBLIC_ZIP")
    if env:
        return Path(env)
    return ROOT.parent / "public" / PUBLIC_ZIP


def _version() -> str:
    raw = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    return raw or "0.0.0"


def _stamp() -> tuple[str, str]:
    now = datetime.now(ZoneInfo("America/Chicago"))
    tag = now.strftime("%Y-%m-%d-%H%MCT")
    hour12 = now.hour % 12 or 12
    ampm = "AM" if now.hour < 12 else "PM"
    when = f"{now.day} {now.strftime('%b %Y')} ~{hour12}:{now.strftime('%M')} {ampm} CT"
    return tag, when


def _skip(path: Path) -> bool:
    if path.name in SKIP_FILE_NAMES or path.suffix in SKIP_SUFFIXES:
        return True
    if path.name == PUBLIC_ZIP:
        return True
    if path.name.startswith(".env") and path.name != ".env.example":
        return True
    return any(part in SKIP_DIR_NAMES for part in path.parts)


def _copy_tree(src: Path, dst: Path) -> list[Path]:
    sqlite_jobs: list[Path] = []
    for root, dirs, files in os.walk(src):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if d not in SKIP_DIR_NAMES]
        rel = root_p.relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            fp = root_p / name
            if _skip(fp):
                continue
            out = target_dir / name
            if fp.suffix == ".sqlite":
                sqlite_jobs.append(fp)
                continue
            shutil.copy2(fp, out)
    return sqlite_jobs


def _backup_sqlite(src: Path, dst_root: Path, src_root: Path) -> None:
    dest = dst_root / src.relative_to(src_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=10)
    try:
        dst_conn = sqlite3.connect(str(dest))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _zip_dir(folder: Path, zip_path: Path) -> None:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in folder.rglob("*"):
            if fp.is_file():
                zf.write(fp, fp.relative_to(folder.parent))


def main(note: str = "") -> int:
    ver = _version()
    major = ".".join(ver.split(".")[:2]) if ver.count(".") >= 1 else ver
    tag, when = _stamp()
    name = f"Agent{major}-{tag}"
    saves = _saves_dir()
    artifacts = _artifacts_dir()
    dest = saves / name
    if dest.exists():
        shutil.rmtree(dest)
    tree = dest / TREE_NAME
    tree.mkdir(parents=True)

    sqlite_jobs = _copy_tree(ROOT, tree)
    for db in sqlite_jobs:
        try:
            _backup_sqlite(db, tree, ROOT)
        except sqlite3.Error as exc:
            print(f"WARN: sqlite backup failed for {db}: {exc} — copying file bytes", file=sys.stderr)
            shutil.copy2(db, tree / db.relative_to(ROOT))

    body = (
        f"Agent {major} — {when}\n"
        f"VERSION {ver}\n"
        f"{note.strip() or 'Standing save.'}\n"
        "\n"
        "Paper book, ledger snapshot, X Money, walk-forward, decision archive included.\n"
        "Live stays OFF. No API keys.\n"
        f"Folder name is {TREE_NAME}.\n"
    )
    (dest / "SAVE.txt").write_text(body, encoding="utf-8")
    (tree / "SAVE.txt").write_text(body, encoding="utf-8")
    (saves / "CURRENT.txt").write_text(
        f"{name}\n{dest}\nVERSION {ver}\n{when}\n", encoding="utf-8"
    )

    zip_path = artifacts / f"{name}.zip"
    _zip_dir(dest, zip_path)

    public = _public_zip_path()
    public.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(zip_path, public)

    print(dest)
    print(zip_path)
    print(public)
    print(f"files {sum(1 for p in dest.rglob('*') if p.is_file())}")
    print(f"zip_bytes {zip_path.stat().st_size}")
    return 0


if __name__ == "__main__":
    sys.exit(main(" ".join(sys.argv[1:])))
