"""Offline, self-contained backups for the data cabinet server."""
import json
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from common import VERSION, check, files, linked, safejoin

SCHEMA = "datacabinet-backup/v1"


def _copy_tree(source, target):
    """Copy regular files only; managed data must never contain directory links."""
    source, target = Path(source), Path(target)
    target.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        return
    check(source.is_dir() and not linked(source), "备份源目录无效或包含链接")
    for relative, file in files(source):
        destination = safejoin(target, relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, destination)


def _snapshot_sqlite(source, target):
    check(source.is_file() and not linked(source), "找不到数据柜索引")
    target.parent.mkdir(parents=True, exist_ok=True)
    origin = sqlite3.connect(source)
    snapshot = sqlite3.connect(target)
    try:
        origin.backup(snapshot)
    finally:
        # sqlite3's context manager commits/rolls back but does not close.  On
        # Windows an open handle prevents the staging directory being renamed.
        snapshot.close()
        origin.close()


def _external_registrations(index):
    db = sqlite3.connect(index)
    try:
        return [
            {"name": name, "path": path}
            for name, path in db.execute(
                "SELECT name,external FROM dataset WHERE external IS NOT NULL ORDER BY name"
            )
        ]
    finally:
        db.close()


def create_backup(data_root, host_config, backup_parent):
    """Create a complete offline backup while the data cabinet service is stopped."""
    root, config, parent = Path(data_root).resolve(), Path(host_config).resolve(), Path(backup_parent).resolve()
    check(root.is_dir() and config.is_dir(), "数据目录或服务端配置目录无效")
    check(not parent.is_relative_to(root), "备份位置不能位于数据目录内")
    parent.mkdir(parents=True, exist_ok=True)
    base = root / ".datacabinet"
    index = base / "index.sqlite"
    check(base.is_dir() and not linked(base), "找不到数据柜内部目录")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = parent / f"DataCabinet-backup-{stamp}"
    suffix = 2
    while final.exists():
        final = parent / f"DataCabinet-backup-{stamp}-{suffix}"
        suffix += 1
    staging = parent / f".{final.name}-{uuid.uuid4().hex}.new"
    try:
        _copy_tree(root / "datasets", staging / "datasets")
        _copy_tree(base / "objects", staging / ".datacabinet" / "objects")
        _copy_tree(base / "trash", staging / ".datacabinet" / "trash")
        _snapshot_sqlite(index, staging / ".datacabinet" / "index.sqlite")
        _copy_tree(config, staging / "host")
        manifest = {
            "schema": SCHEMA,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "app_version": VERSION,
            "external_directories_not_copied": _external_registrations(index),
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        staging.replace(final)
        return final
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _read_manifest(backup):
    backup = Path(backup).resolve()
    check(backup.is_dir() and not linked(backup), "不是有效的数据柜备份目录")
    try:
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("不是有效的数据柜备份目录") from error
    check(manifest.get("schema") == SCHEMA, "不支持的备份格式")
    check((backup / ".datacabinet" / "index.sqlite").is_file(), "备份中缺少 SQLite 索引")
    check(isinstance(manifest.get("external_directories_not_copied", []), list), "备份清单无效")
    manifest.setdefault("external_directories_not_copied", [])
    return backup, manifest


def restore_backup(backup, data_root, host_config):
    """Restore an offline backup and preserve the replaced state for manual rollback."""
    backup, manifest = _read_manifest(backup)
    root, config = Path(data_root).resolve(), Path(host_config).resolve()
    check(root.is_dir() and config.parent.is_dir(), "数据目录或配置目录无效")
    check(not backup.is_relative_to(root), "不能从数据目录内的备份恢复")
    token = uuid.uuid4().hex
    staging = root.parent / f".datacabinet-restore-{token}.new"
    data_rollback = root / f".restore-before-{token}"
    config_rollback = config.parent / f".{config.name}-restore-before-{token}"
    new_data, new_config = [], False
    try:
        _copy_tree(backup / "datasets", staging / "datasets")
        _copy_tree(backup / ".datacabinet" / "objects", staging / ".datacabinet" / "objects")
        _copy_tree(backup / ".datacabinet" / "trash", staging / ".datacabinet" / "trash")
        _snapshot_sqlite(backup / ".datacabinet" / "index.sqlite", staging / ".datacabinet" / "index.sqlite")
        _copy_tree(backup / "host", staging / "host")

        data_rollback.mkdir(parents=True, exist_ok=False)
        for name in (".datacabinet", "datasets"):
            current = root / name
            if current.exists():
                current.replace(data_rollback / name)
        if config.exists():
            config.replace(config_rollback)
        for name in (".datacabinet", "datasets"):
            source = staging / name
            source.replace(root / name)
            new_data.append(root / name)
        (staging / "host").replace(config)
        new_config = True
        staging.rmdir()
        return {
            "created_at": manifest["created_at"],
            "data_rollback": str(data_rollback),
            "config_rollback": str(config_rollback) if config_rollback.exists() else "",
            "external_directories_not_copied": manifest["external_directories_not_copied"],
        }
    except Exception:
        for path in new_data:
            shutil.rmtree(path, ignore_errors=True)
        if new_config and config.exists():
            shutil.rmtree(config, ignore_errors=True)
        if data_rollback.exists():
            for name in (".datacabinet", "datasets"):
                previous = data_rollback / name
                if previous.exists():
                    previous.replace(root / name)
            data_rollback.rmdir()
        if config_rollback.exists():
            config_rollback.replace(config)
        shutil.rmtree(staging, ignore_errors=True)
        raise
