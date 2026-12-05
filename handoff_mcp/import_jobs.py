"""Durable, retryable document imports with one result for each selected source."""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .locking import StateLock
from .web_import import extract_local_document, fetch_document, import_capabilities, normalize_url


MAX_ITEMS = 200
_EXTENSIONS = {".md", ".markdown", ".txt", ".html", ".htm", ".pdf"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _identifier(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError(f"{field} 必须是 32 位十六进制 ID")
    return value


def _label(value, field):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
        raise ValueError(f"{field} 必须为 1 至 128 个字符")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{field} 不能包含控制字符")
    return value.strip()


def _renderer(value):
    if value not in ("static", "dynamic"):
        raise ValueError("renderer 必须是 static 或 dynamic")
    return value


def _atomic_json(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".import-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(content, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class ImportJobs:
    """A job's OS lock serializes retries and is released automatically after a crash."""

    def __init__(self, store):
        self.store = store
        self.directory = store.directory / "imports"

    def _job_directory(self, job_id):
        return self.directory / _identifier(job_id, "job_id")

    def _save(self, job):
        job["updated_at"] = _now()
        counts = {name: sum(item["status"] == name for item in job["items"])
                  for name in ("pending", "running", "succeeded", "failed")}
        job["counts"] = {"total": len(job["items"]), **counts}
        _atomic_json(self._job_directory(job["job_id"]) / "job.json", job)

    def read_import_job(self, job_id):
        path = self._job_directory(job_id) / "job.json"
        if not path.is_file():
            raise ValueError("导入任务不存在")
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("导入任务记录无法读取") from exc
        if job.get("job_id") != job_id or not isinstance(job.get("items"), list):
            raise ValueError("导入任务记录无效")
        return job

    def list_import_jobs(self, project=None, limit=20):
        if project is not None:
            project = _label(project, "project")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit 必须在 1 至 100 之间")
        jobs = []
        for path in self.directory.glob("*/job.json"):
            job = self.read_import_job(path.parent.name)
            if project is None or job["project"] == project:
                jobs.append({key: value for key, value in job.items() if key != "items"})
        jobs.sort(key=lambda item: item["updated_at"], reverse=True)
        return {"jobs": jobs[:limit]}

    @staticmethod
    def import_capabilities():
        return {**import_capabilities(), "max_batch_items": MAX_ITEMS,
                "local_extensions": sorted(_EXTENSIONS)}

    def start_import(self, *, project, group, urls=None, directory=None, recursive=True,
                     renderer="static"):
        project, group = _label(project, "project"), _label(group, "group")
        renderer = _renderer(renderer)
        if type(recursive) is not bool:
            raise ValueError("recursive 必须是布尔值")
        if (urls is None) == (directory is None):
            raise ValueError("urls 和 directory 必须且只能提供一个")
        sources = self._url_sources(urls) if urls is not None else self._directory_sources(directory, recursive)
        if not sources:
            raise ValueError("没有可导入的文档")
        self.store.create_group(project, group)
        job = {"job_id": uuid.uuid4().hex, "project": project, "group": group,
               "renderer": renderer, "status": "running", "created_at": _now(), "items": []}
        for source in sources:
            job["items"].append({"item_id": uuid.uuid4().hex, **source, "status": "pending",
                                 "attempts": 0, "history": []})
        job_directory = self._job_directory(job["job_id"])
        job_directory.mkdir(parents=True, exist_ok=False)
        with StateLock(job_directory):
            self._save(job)
            return self._run(job)

    @staticmethod
    def _url_sources(urls):
        if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_ITEMS:
            raise ValueError(f"urls 必须包含 1 至 {MAX_ITEMS} 个链接")
        if any(not isinstance(url, str) or not url.strip() or len(url) > 4096 for url in urls):
            raise ValueError("每个 URL 必须为非空字符串，长度不超过 4096")
        # Invalid destinations become individual failures so other links can finish.
        return [{"source_type": "url", "source": url.strip()} for url in dict.fromkeys(urls)]

    @staticmethod
    def _directory_sources(directory, recursive):
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError("directory 必须是本地目录路径")
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("导入目录不存在")
        sources = []
        for folder, directories, filenames in os.walk(root, followlinks=False):
            directories[:] = sorted(name for name in directories if not (Path(folder) / name).is_symlink())
            for name in sorted(filenames):
                path = Path(folder) / name
                if path.suffix.lower() not in _EXTENSIONS:
                    continue
                sources.append({"source_type": "path", "source": str(path), "root": str(root)})
                if len(sources) > MAX_ITEMS:
                    raise ValueError(f"每次目录导入最多支持 {MAX_ITEMS} 个文档，请选择更小的目录")
            if not recursive:
                break
        return sources

    def retry_import(self, job_id, item_ids=None):
        directory = self._job_directory(job_id)
        if not directory.is_dir():
            raise ValueError("导入任务不存在")
        if item_ids is not None:
            if not isinstance(item_ids, list) or not 1 <= len(item_ids) <= MAX_ITEMS:
                raise ValueError("item_ids 必须为非空 ID 列表")
            item_ids = {_identifier(item, "item_id") for item in item_ids}
        with StateLock(directory):
            job = self.read_import_job(job_id)
            known = {item["item_id"] for item in job["items"]}
            if item_ids is not None and not item_ids <= known:
                raise ValueError("item_ids 包含其他任务或不存在的条目")
            return self._run(job, item_ids)

    def _run(self, job, selected=None):
        job["status"] = "running"
        self._save(job)
        for item in job["items"]:
            if item["status"] == "succeeded" or selected is not None and item["item_id"] not in selected:
                continue
            if item["status"] == "running" and item["history"]:
                item["history"][-1].update(status="interrupted", finished_at=_now())
            item["attempts"] += 1
            item["status"] = "running"
            item.pop("error", None)
            attempt = {"attempt": item["attempts"], "status": "running", "started_at": _now()}
            item["history"].append(attempt)
            self._save(job)
            try:
                document = self._import_item(job, item)
                item["document"] = {key: document[key] for key in
                                    ("document_id", "version", "artifact", "title", "sha256")}
                item["status"] = "succeeded"
            except Exception as exc:
                # A failed adapter must not discard the successful items in the batch.
                item["status"] = "failed"
                item["error"] = str(exc)[:1000] if isinstance(exc, ValueError) else type(exc).__name__
                attempt["error"] = item["error"]
            attempt.update(status=item["status"], finished_at=_now())
            self._save(job)
        statuses = {item["status"] for item in job["items"]}
        if statuses == {"succeeded"}:
            job["status"] = "completed"
        elif "succeeded" in statuses:
            job["status"] = "partial"
        else:
            job["status"] = "failed"
        self._save(job)
        return job

    def _import_item(self, job, item):
        if item["source_type"] == "url":
            requested_url = normalize_url(item["source"])
            title, markdown, final = fetch_document(requested_url, renderer=job["renderer"])
            return self.store.store_document(project=job["project"], group=job["group"], title=title,
                                             markdown=markdown, source_key=requested_url, source_url=final)
        path = Path(item["source"])
        root = Path(item["root"]).resolve()
        try:
            path.resolve().relative_to(root)
        except ValueError as exc:
            raise ValueError("本地文档指向所选目录之外") from exc
        if path.is_symlink():
            raise ValueError("目录导入不读取符号链接文件")
        title, markdown = extract_local_document(path)
        return self.store.store_document(project=job["project"], group=job["group"], title=title,
                                         markdown=markdown, source_key="file:" + str(path))

    def refresh_document(self, document_id, expected_version, renderer="static"):
        renderer = _renderer(renderer)
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version 必须为正整数")
        current = self.store.read_document(document_id)
        if current["version"] != expected_version:
            raise ValueError("文档版本冲突，请先读取最新版本")
        if current.get("source_url"):
            title, markdown, final = fetch_document(current["source_url"], renderer=renderer)
            return self.store.update_document(document_id, expected_version, title=title,
                                               markdown=markdown, source_url=final)
        if current["source_key"].startswith("file:"):
            path = self._imported_path(document_id, current["source_key"])
            title, markdown = extract_local_document(path)
            return self.store.update_document(document_id, expected_version, title=title, markdown=markdown)
        raise ValueError("此文档没有可刷新的链接或目录导入来源")

    def _imported_path(self, document_id, source_key):
        # Only previously selected directory files qualify for local refresh.
        for record in self.directory.glob("*/job.json"):
            job = self.read_import_job(record.parent.name)
            for item in job["items"]:
                if (item["source_type"] == "path"
                        and item.get("document", {}).get("document_id") == document_id
                        and source_key == "file:" + item["source"]):
                    path = Path(item["source"])
                    try:
                        path.resolve().relative_to(Path(item["root"]).resolve())
                    except ValueError as exc:
                        raise ValueError("文档来源已指向导入目录之外") from exc
                    if path.is_symlink():
                        raise ValueError("文档来源已变成符号链接")
                    return path
        raise ValueError("找不到此文档的目录导入记录")
