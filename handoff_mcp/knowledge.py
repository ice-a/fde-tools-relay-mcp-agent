"""Immutable Markdown snapshots and a rebuildable, project-scoped discovery index."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .contracts import MEMORY_STATUSES, SNAPSHOT_ID_PATTERN
from .locking import StateLock


_ID = re.compile(SNAPSHOT_ID_PATTERN)
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_MAX_BODY = 2 * 1024 * 1024
_SCHEMA_VERSION = 2

# Synonyms stay local and deterministic. User aliases extend these per project.
_SEARCH_ALIASES = {
    "android": ["安卓", "安卓应用"], "ios": ["苹果", "iphone"],
    "javascript": ["js", "前端脚本"], "python": ["py"],
    "pagination": ["分页", "翻页"], "cursor": ["游标", "next_cursor"],
    "signature": ["签名", "请求签名"], "hook": ["插桩", "钩子", "动态注入"],
    "decompile": ["反编译", "jadx"], "har": ["抓包", "网络记录", "请求记录"],
    "test": ["测试", "回归"], "dependency": ["依赖"], "manifest": ["清单", "权限清单"],
    "timeout": ["超时"], "retry": ["重试"], "memory": ["记忆", "经验"],
    "decrypt": ["解密"], "encrypt": ["加密"], "parse": ["解析"],
}
_QUESTION_WORDS = re.compile(r"如何|怎么|怎样|请问|为什么|怎么办|处理|解决|问题|方法|进行|需要|一个|的|了|吗|呢")


def _strings(value, field, limit=64):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{field} 必须是最多 {limit} 项的列表")
    return list(dict.fromkeys(_label(item, field, 256) for item in value))


def _applicability(value):
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - {"technologies", "versions", "prerequisites"}:
        raise ValueError("applicability 仅支持 technologies、versions、prerequisites")
    return {field: _strings(value.get(field), field) for field in ("technologies", "versions", "prerequisites")}


def _label(value, field, limit, *, allow_empty=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"{field} 必须是最多 {limit} 个字符的单行文本")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(f"{field} 不能为空")
    return value


def _markdown(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("markdown 必须是非空正文")
    if len(value.encode("utf-8")) > _MAX_BODY:
        raise ValueError("Markdown 正文不能超过 2 MiB")
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _identifier(value, field):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field} 必须为 32 位小写十六进制 ID")
    return value


def _version(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("version 必须是正整数")
    return value


def _scope(project, group):
    return _label(project, "project", 128), _label(group, "group", 128)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _identity(*parts):
    return _sha(json.dumps(parts, ensure_ascii=False, separators=(",", ":")))[:32]


def _folder(name):
    # Friendly prefix plus hash handles reserved filenames, case-insensitive disks and slashes.
    prefix = re.sub(r"[^\w-]+", "-", name).strip("-")[:20]
    return f"{prefix}-{_sha(name)[:16]}"


def _sections(markdown):
    """Map heading selectors to the character range including each heading's subtree."""
    headings = []
    previous = None
    fence = ""
    offset = 0
    for line in markdown.splitlines(keepends=True):
        text = line.rstrip("\r\n")
        marker = _FENCE.match(text)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            previous = None
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            previous = None
        elif match := _HEADING.match(text):
            label = re.sub(r"[ \t]+#+[ \t]*$", "", match[2] or "").strip()
            if label:
                headings.append((len(match[1]), label, offset))
            previous = None
        elif previous and (match := _SETEXT.match(text)):
            headings.append((1 if match[1][0] == "=" else 2, previous[1], previous[0]))
            previous = None
        elif text.strip() and not text.startswith(("    ", "\t", ">", "- ", "* ", "+ ")):
            previous = (offset, text.strip())
        else:
            previous = None
        offset += len(line)

    sections = {}
    open_headings = []
    occurrences = {}
    for level, label, start in headings:
        while open_headings and open_headings[-1][0] >= level:
            _, name = open_headings.pop()
            sections[name][1] = start
        number = occurrences.get(label, 0) + 1
        name = label if number == 1 else f"{label} ({number})"
        while name in sections:
            number += 1
            name = f"{label} ({number})"
        occurrences[label] = number
        sections[name] = [start, len(markdown)]
        open_headings.append((level, name))
    return sections


def _excerpt(markdown, terms):
    folded = markdown.casefold()
    positions = (folded.find(term) for term in terms)
    position = min((position for position in positions if position >= 0), default=0)
    start = max(0, position - 45)
    sample = " ".join(markdown[start:start + 200].split())
    return ("…" if start else "") + sample + ("…" if start + 200 < len(markdown) else "")


def _write_file(path, content):
    """Publish only a complete file, and never overwrite an existing revision."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise ValueError("目标版本已存在")
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp")
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _load_file(path):
    header, separator, markdown = path.read_bytes().decode("utf-8").partition("\n---\n")
    if not separator or not header.startswith("---\n"):
        raise ValueError("Markdown 快照缺少版本元数据")
    metadata = json.loads(header[4:])
    if not isinstance(metadata, dict) or metadata.get("sha256") != _sha(markdown):
        raise ValueError("Markdown 快照与保存时的哈希不符")
    return metadata, markdown


class KnowledgeStore:
    """A library lives alongside the legacy session files; its lock is independent."""

    def __init__(self, state_dir):
        self.directory = Path(state_dir) / "library"
        self.index_path = self.directory / "index.sqlite3"
        self._dirty = self.directory / ".index-dirty"
        self._pending = self.directory / ".pending-library.json"
        self._lock = StateLock(self.directory)

    def _group_dir(self, project, group):
        return self.directory / "projects" / _folder(project) / _folder(group)

    def _snapshot_path(self, metadata):
        kind = metadata["kind"]
        if kind not in ("document", "memory"):
            raise ValueError("未知知识条目类型")
        project, group = _scope(metadata["project"], metadata["group"])
        item_id = _identifier(metadata[f"{kind}_id"], f"{kind}_id")
        return self._group_dir(project, group) / kind / item_id / f"{_version(metadata['version'])}.md"

    @contextmanager
    def _database(self, *, write=False):
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            with self._lock, closing(sqlite3.connect(self.index_path)) as db, db:
                self._recover_batch()
                db.row_factory = sqlite3.Row
                if self._dirty.exists() or db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
                    self._rebuild(db)
                yield db
                if write:
                    db.commit()
                    self._dirty.unlink(missing_ok=True)
        except sqlite3.Error as exc:
            raise ValueError(f"知识库索引访问失败: {exc}") from exc

    def _rebuild(self, db):
        self._dirty.touch()
        db.executescript("""
            DROP TABLE IF EXISTS entries;
            DROP TABLE IF EXISTS knowledge_groups;
            DROP TABLE IF EXISTS revisions;
            CREATE TABLE knowledge_groups (
                project TEXT NOT NULL, group_name TEXT NOT NULL, public INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (project, group_name)
            );
            CREATE TABLE revisions (
                kind TEXT NOT NULL, item_id TEXT NOT NULL, version INTEGER NOT NULL, path TEXT NOT NULL,
                PRIMARY KEY(kind, item_id, version)
            );
            CREATE TABLE entries (
                kind TEXT NOT NULL, item_id TEXT NOT NULL, project TEXT NOT NULL,
                group_name TEXT NOT NULL, version INTEGER NOT NULL, title TEXT NOT NULL,
                markdown TEXT NOT NULL, title_key TEXT NOT NULL, search_text TEXT NOT NULL, metadata TEXT NOT NULL,
                digests TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(kind, item_id)
            );
            CREATE INDEX by_group ON entries(project, group_name, kind);
        """)
        projects = self.directory / "projects"
        for path in projects.glob("*/*/group.json"):
            scope = json.loads(path.read_text(encoding="utf-8"))
            project, group = _scope(scope["project"], scope["group"])
            if path.parent != self._group_dir(project, group):
                raise ValueError("分组元数据路径不一致")
            db.execute("INSERT INTO knowledge_groups VALUES (?, ?, ?)", (project, group, bool(scope.get("public", False))))
        for path in projects.glob("*/*/*/*/*.md"):
            metadata, markdown = _load_file(path)
            if self._snapshot_path(metadata) != path:
                raise ValueError("Markdown 快照的版本或位置不一致")
            self._index(db, metadata, markdown)
        # Historical snapshots retain their original location after a group rename.
        # Empty groups marked as renamed stay on disk for audit and are hidden from discovery.
        for path in projects.glob("*/*/group.json"):
            scope = json.loads(path.read_text(encoding="utf-8"))
            if scope.get("renamed_to"):
                db.execute("DELETE FROM knowledge_groups WHERE project=? AND group_name=?",
                           (scope["project"], scope["group"]))
        db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
        db.commit()
        self._dirty.unlink(missing_ok=True)

    def _ensure_group(self, db, project, group):
        path = self._group_dir(project, group) / "group.json"
        if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("renamed_to"):
            raise ValueError("该分组已改名，请使用新分组")
        if not path.exists():
            self._dirty.touch()
            _write_file(path, json.dumps({"project": project, "group": group}, ensure_ascii=False, indent=2))
        db.execute("INSERT OR IGNORE INTO knowledge_groups(project, group_name) VALUES (?, ?)", (project, group))

    def create_group(self, project, group, public=False):
        project, group = _scope(project, group)
        if type(public) is not bool:
            raise ValueError("public 必须是布尔值")
        with self._database(write=True) as db:
            self._ensure_group(db, project, group)
            scope = json.loads((self._group_dir(project, group) / "group.json").read_text(encoding="utf-8"))
            if scope.get("renamed_to"):
                raise ValueError("该分组已改名，请使用新分组")
            if public and not scope.get("public"):
                scope["public"] = True
                self._commit_batch(db, {self._group_dir(project, group) / "group.json": json.dumps(scope, ensure_ascii=False)})
            visibility = db.execute("SELECT public FROM knowledge_groups WHERE project=? AND group_name=?",
                                    (project, group)).fetchone()[0]
        return {"project": project, "group": group, "public": bool(visibility)}

    def list_groups(self, project=None, public_only=False):
        if type(public_only) is not bool:
            raise ValueError("public_only 必须是布尔值")
        conditions = []
        params = []
        if project is not None:
            conditions.append("g.project=?")
            params.append(_label(project, "project", 128))
        if public_only:
            conditions.append("g.public=1")
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._database() as db:
            rows = db.execute(f"""
                SELECT g.project, g.group_name AS "group", g.public,
                       COUNT(CASE e.kind WHEN 'document' THEN 1 END) AS document_count,
                       COUNT(CASE e.kind WHEN 'memory' THEN 1 END) AS memory_count
                FROM knowledge_groups g LEFT JOIN entries e
                    ON e.project=g.project AND e.group_name=g.group_name
                {where} GROUP BY g.project, g.group_name ORDER BY g.project, g.group_name
            """, params)
            return {"groups": [{**dict(row), "public": bool(row["public"])} for row in rows]}

    def _index(self, db, metadata, markdown):
        kind = metadata["kind"]
        item_id = metadata[f"{kind}_id"]
        project, group = metadata["project"], metadata["group"]
        digests = {}
        if kind == "document":
            digests = {name: _sha(markdown[start:end]) for name, (start, end) in _sections(markdown).items()}
            digests[""] = metadata["sha256"]
        searchable = "\n".join((project, group, metadata["title"], markdown,
                                " ".join(metadata.get("aliases", [])),
                                json.dumps(metadata.get("applicability", {}), ensure_ascii=False))).casefold()
        db.execute("INSERT OR IGNORE INTO knowledge_groups(project, group_name) VALUES (?, ?)", (project, group))
        snapshot = str(self._snapshot_path(metadata).relative_to(self.directory))
        existing = db.execute("SELECT path FROM revisions WHERE kind=? AND item_id=? AND version=?",
                              (kind, item_id, metadata["version"])).fetchone()
        if existing and existing[0] != snapshot:
            raise ValueError("同一条目版本存在多个快照位置")
        db.execute("INSERT OR IGNORE INTO revisions VALUES (?, ?, ?, ?)",
                   (kind, item_id, metadata["version"], snapshot))
        db.execute("""
            INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (kind, item_id) DO UPDATE SET
                project=excluded.project, group_name=excluded.group_name,
                version=excluded.version, title=excluded.title, markdown=excluded.markdown,
                title_key=excluded.title_key, search_text=excluded.search_text, metadata=excluded.metadata,
                digests=excluded.digests, created_at=excluded.created_at
            WHERE excluded.version > entries.version
        """, (kind, item_id, project, group, metadata["version"], metadata["title"], markdown,
              metadata["title"].casefold(), searchable, json.dumps(metadata, ensure_ascii=False),
              json.dumps(digests, ensure_ascii=False),
              metadata["created_at"]))

    @staticmethod
    def _row(db, kind, item_id):
        return db.execute("SELECT * FROM entries WHERE kind=? AND item_id=?", (kind, item_id)).fetchone()

    def _resolve(self, db, kind, item_id, version=None):
        item_id = _identifier(item_id, f"{kind}_id")
        row = self._row(db, kind, item_id)
        if row is None:
            raise ValueError(f"{kind} 条目不存在")
        version = row["version"] if version is None else _version(version)
        metadata = json.loads(row["metadata"])
        if version == row["version"]:
            return metadata, row["markdown"], row["version"]
        revision = db.execute("SELECT path FROM revisions WHERE kind=? AND item_id=? AND version=?",
                              (kind, item_id, version)).fetchone()
        if revision is None:
            raise ValueError(f"{kind} 版本 {version} 不存在")
        path = self.directory / revision[0]
        if not path.is_file():
            raise ValueError(f"{kind} 版本 {version} 不存在")
        stored, markdown = _load_file(path)
        if self._snapshot_path(stored) != path:
            raise ValueError("Markdown 快照的版本或位置不一致")
        return stored, markdown, row["version"]

    def _publish(self, db, metadata, markdown):
        self._ensure_group(db, metadata["project"], metadata["group"])
        metadata["created_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        metadata["sha256"] = _sha(markdown)
        header = json.dumps(metadata, ensure_ascii=False, indent=2)
        # Repair the derived index on next open if the writer dies after publishing the file.
        self._dirty.touch()
        _write_file(self._snapshot_path(metadata), f"---\n{header}\n---\n{markdown}")
        self._index(db, metadata, markdown)

    @staticmethod
    def _public(metadata):
        kind = metadata["kind"]
        result = {key: value for key, value in metadata.items() if key != "citation_hashes"}
        result["artifact"] = f"relay:{kind}:{metadata[f'{kind}_id']}:{metadata['version']}"
        return result

    def _document(self, metadata, markdown, latest, section=None):
        sections = _sections(markdown)
        if section is not None and not isinstance(section, str):
            raise ValueError("section 必须是小节名称")
        if section:
            if section not in sections:
                raise ValueError("指定版本中没有此小节")
            start, end = sections[section]
            markdown = markdown[start:end]
        return {**self._public(metadata), "markdown": markdown, "sections": list(sections),
                "versions": list(range(1, latest + 1))}

    def store_document(self, *, project, group, title, markdown, source_key, source_url=None, aliases=None):
        project, group = _scope(project, group)
        title = _label(title, "title", 512)
        markdown = _markdown(markdown)
        source_key = _label(source_key, "source_key", 4096)
        aliases = _strings(aliases, "aliases")
        if source_url is not None:
            source_url = _label(source_url, "source_url", 4096)
            url = urlsplit(source_url)
            if url.scheme not in ("https", "http") or not url.hostname or url.username is not None or url.password is not None:
                raise ValueError("source_url 必须是不含凭据的 HTTP(S) URL")
        item_id = _identity(project, group, source_key)
        with self._database(write=True) as db:
            row = self._row(db, "document", item_id)
            if row is None:
                # A moved item retains its identity and may be refreshed through the new group.
                for candidate in db.execute("SELECT * FROM entries WHERE kind='document' AND project=? AND group_name=?",
                                            (project, group)):
                    if json.loads(candidate["metadata"]).get("source_key") == source_key:
                        row = candidate
                        item_id = row["item_id"]
                        break
            if row:
                current = json.loads(row["metadata"])
                if (row["markdown"] == markdown and row["title"] == title
                        and current.get("source_url") == source_url and current.get("aliases", []) == aliases):
                    return self._document(current, markdown, row["version"])
            version = row["version"] + 1 if row else 1
            metadata = {"kind": "document", "document_id": item_id, "version": version,
                        "project": row["project"] if row else project,
                        "group": row["group_name"] if row else group,
                        "title": title, "source_key": source_key, "aliases": aliases}
            if row and current.get("archived"):
                metadata["archived"] = True
            if source_url is not None:
                metadata["source_url"] = source_url
            self._publish(db, metadata, markdown)
            return self._document(metadata, markdown, version)

    def read_document(self, document_id, version=None, section=None):
        with self._database() as db:
            return self._document(*self._resolve(db, "document", document_id, version), section)

    def _citations(self, db, project, citations, status, public_groups=None):
        allowed = self._public_scopes(db, public_groups)
        if not isinstance(citations, list) or len(citations) > 64:
            raise ValueError("citations 必须是最多 64 项的列表")
        if status in ("documented", "verified") and not citations:
            raise ValueError("有出处的记忆至少需要一个文档引用")
        normalized = []
        hashes = []
        sources = {}
        for citation in citations:
            if not isinstance(citation, dict) or set(citation) - {"document_id", "version", "section"}:
                raise ValueError("citation 必须包含文档 ID 和固定版本，可选 section")
            doc = _identifier(citation.get("document_id"), "document_id")
            ver = _version(citation.get("version"))
            section = citation.get("section", "")
            if not isinstance(section, str):
                raise ValueError("section 必须是小节名称")
            if (doc, ver) not in sources:
                metadata, markdown, _ = self._resolve(db, "document", doc, ver)
                current = self._row(db, "document", doc)
                if current["project"] != project:
                    if (current["project"], current["group_name"]) not in allowed:
                        raise ValueError("跨项目引用需要显式选择公开分组")
                sources[doc, ver] = markdown, _sections(markdown)
            markdown, sections = sources[doc, ver]
            if section and section not in sections:
                raise ValueError("指定版本中没有引用的小节")
            start, end = sections[section] if section else (0, len(markdown))
            hashes.append(_sha(markdown[start:end]))
            normalized.append({"document_id": doc, "version": ver, "section": section})
        return normalized, hashes

    @staticmethod
    def _stale(db, metadata, cache):
        for citation, digest in zip(metadata["citations"], metadata["citation_hashes"]):
            doc = citation["document_id"]
            if doc not in cache:
                row = db.execute("SELECT digests FROM entries WHERE kind='document' AND item_id=?", (doc,)).fetchone()
                cache[doc] = json.loads(row[0]) if row else {}
            if cache[doc].get(citation["section"]) != digest:
                return True
        return False

    def _memory(self, db, metadata, markdown, latest):
        stale = self._stale(db, metadata, {})
        source_unavailable = self._source_unavailable(db, metadata)
        return {**self._public(metadata), "markdown": markdown, "stale": stale,
                "source_unavailable": source_unavailable,
                "needs_review": stale or source_unavailable or bool(metadata.get("conflicts")),
                "versions": list(range(1, latest + 1))}

    @staticmethod
    def _source_unavailable(db, metadata):
        selected = {(scope["project"], scope["group"]) for scope in metadata.get("public_groups", [])}
        for citation in metadata["citations"]:
            row = db.execute("""SELECT e.project, e.group_name, e.metadata, g.public FROM entries e
                                LEFT JOIN knowledge_groups g ON g.project=e.project AND g.group_name=e.group_name
                                WHERE e.kind='document' AND e.item_id=?""", (citation["document_id"],)).fetchone()
            if row is None or json.loads(row["metadata"]).get("archived"):
                return True
            if row["project"] != metadata["project"] and (not row["public"] or (row["project"], row["group_name"]) not in selected):
                return True
        return False

    def save_memory(self, *, project, group, title, markdown, citations, status="documented",
                    memory_id=None, expected_version=None, evidence=None, applicability=None,
                    aliases=None, public_groups=None):
        project, group = _scope(project, group)
        title = _label(title, "title", 512)
        markdown = _markdown(markdown)
        requested_applicability, requested_aliases = applicability, aliases
        applicability = _applicability(applicability)
        aliases = _strings(aliases, "aliases")
        if status not in MEMORY_STATUSES:
            raise ValueError("无效的记忆状态")
        evidence = [] if evidence is None else evidence
        if not isinstance(evidence, list) or len(evidence) > 64:
            raise ValueError("evidence 必须是最多 64 项的列表")
        evidence = [_label(item, "evidence", 4096) for item in evidence]
        if status == "verified" and not evidence:
            raise ValueError("已验证的记忆需要项目验证证据")
        if memory_id is None and expected_version is not None:
            raise ValueError("expected_version 仅用于修订已有记忆")
        if memory_id is not None and expected_version is None:
            raise ValueError("修订记忆必须填写读取时的 expected_version")
        with self._database(write=True) as db:
            version = 1
            if memory_id is not None:
                memory_id = _identifier(memory_id, "memory_id")
                row = self._row(db, "memory", memory_id)
                if row is None or (row["project"], row["group_name"]) != (project, group):
                    raise ValueError("此分组没有该记忆")
                if _version(expected_version) != row["version"]:
                    raise ValueError("记忆版本冲突，请先读取最新版本")
                version = row["version"] + 1
                previous = json.loads(row["metadata"])
                if requested_applicability is None:
                    applicability = previous.get("applicability", applicability)
                if requested_aliases is None:
                    aliases = previous.get("aliases", aliases)
                if public_groups is None:
                    public_groups = previous.get("public_groups", [])
            else:
                memory_id = uuid.uuid4().hex
            citations, hashes = self._citations(db, project, citations, status, public_groups)
            metadata = {"kind": "memory", "memory_id": memory_id, "project": project, "group": group,
                        "version": version, "title": title, "status": status, "citations": citations,
                        "citation_hashes": hashes, "evidence": evidence, "applicability": applicability,
                        "aliases": aliases, "public_groups": public_groups or []}
            if version > 1:
                previous = json.loads(row["metadata"])
                for field in ("conflicts", "review_history", "merged_from", "merged_into"):
                    if field in previous:
                        metadata[field] = previous[field]
            self._publish(db, metadata, markdown)
            return self._memory(db, metadata, markdown, version)

    def read_memory(self, memory_id, version=None):
        with self._database() as db:
            return self._memory(db, *self._resolve(db, "memory", memory_id, version))

    def _recover_batch(self):
        if not self._pending.exists():
            return
        transaction = json.loads(self._pending.read_text(encoding="utf-8"))
        self._dirty.touch()
        for relative, content in transaction["files"].items():
            path = self._safe_library_path(relative)
            self._replace_file(path, content)
        self._pending.unlink()

    def _safe_library_path(self, relative):
        if not isinstance(relative, str) or "\\" in relative or ":" in relative:
            raise ValueError("无效的知识库相对路径")
        parts = relative.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("知识库路径不能越界")
        path = self.directory.joinpath(*parts)
        if not path.resolve().is_relative_to(self.directory.resolve()):
            raise ValueError("知识库路径不能越界")
        return path

    @staticmethod
    def _replace_file(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp")
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(content.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _commit_batch(self, db, files):
        # Publish one durable intent before changing any snapshots. On interruption the
        # next lock holder completes all files before opening the discovery index.
        relative = {path.relative_to(self.directory).as_posix(): content for path, content in files.items()}
        for name in relative:
            self._safe_library_path(name)
        self._replace_file(self._pending, json.dumps({"files": relative}, ensure_ascii=False))
        self._recover_batch()
        self._rebuild(db)

    def _revision_file(self, metadata, markdown):
        metadata["version"] += 1
        metadata["created_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        metadata["sha256"] = _sha(markdown)
        return self._snapshot_path(metadata), "---\n" + json.dumps(metadata, ensure_ascii=False, indent=2) + "\n---\n" + markdown

    def _public_scopes(self, db, public_groups):
        public_groups = [] if public_groups is None else public_groups
        if not isinstance(public_groups, list) or len(public_groups) > 32:
            raise ValueError("public_groups 必须是最多 32 项的项目分组列表")
        scopes = []
        for scope in public_groups:
            if not isinstance(scope, dict) or set(scope) != {"project", "group"}:
                raise ValueError("public_groups 每项必须包含 project 和 group")
            project, group = _scope(scope["project"], scope["group"])
            row = db.execute("SELECT public FROM knowledge_groups WHERE project=? AND group_name=?", (project, group)).fetchone()
            if row is None or not row[0]:
                raise ValueError("所选跨项目分组尚未公开")
            if (project, group) in scopes:
                raise ValueError("public_groups 不能重复")
            scopes.append((project, group))
        return scopes

    def set_group_visibility(self, project, group, public):
        project, group = _scope(project, group)
        if type(public) is not bool:
            raise ValueError("public 必须是布尔值")
        with self._database(write=True) as db:
            path = self._group_dir(project, group) / "group.json"
            if not path.exists():
                raise ValueError("分组不存在")
            metadata = json.loads(path.read_text(encoding="utf-8"))
            if metadata.get("renamed_to"):
                raise ValueError("分组已改名")
            metadata["public"] = public
            self._commit_batch(db, {path: json.dumps(metadata, ensure_ascii=False, indent=2)})
        return {"project": project, "group": group, "public": public}

    def update_document(self, document_id, expected_version, title=None, markdown=None, group=None,
                        archived=None, aliases=None, source_url=None):
        if archived is not None and type(archived) is not bool:
            raise ValueError("archived 必须是布尔值")
        with self._database(write=True) as db:
            metadata, body, latest = self._resolve(db, "document", document_id)
            before = dict(metadata)
            before_body = body
            if _version(expected_version) != latest:
                raise ValueError("文档版本冲突，请先读取最新版本")
            if title is not None:
                metadata["title"] = _label(title, "title", 512)
            if markdown is not None:
                body = _markdown(markdown)
            if aliases is not None:
                metadata["aliases"] = _strings(aliases, "aliases")
            if group is not None:
                metadata["group"] = _label(group, "group", 128)
                for row in db.execute("SELECT metadata FROM entries WHERE kind='document' AND project=? AND group_name=? AND item_id<>?",
                                      (metadata["project"], metadata["group"], document_id)):
                    if json.loads(row[0]).get("source_key") == metadata["source_key"]:
                        raise ValueError("目标分组已存在相同来源，请先处理重复资料")
            if source_url is not None:
                source_url = _label(source_url, "source_url", 4096)
                parsed = urlsplit(source_url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                    raise ValueError("source_url 必须是不含凭据的 HTTP(S) URL")
                metadata["source_url"] = source_url
            if archived is not None:
                metadata["archived"] = archived
            if metadata == before and body == before_body:
                return self._document(metadata, body, latest)
            metadata["version"] += 1
            self._publish(db, metadata, body)
            return self._document(metadata, body, metadata["version"])

    def rename_group(self, project, group, new_group):
        project, group = _scope(project, group)
        new_group = _label(new_group, "new_group", 128)
        with self._database(write=True) as db:
            row = db.execute("SELECT public FROM knowledge_groups WHERE project=? AND group_name=?", (project, group)).fetchone()
            if row is None:
                raise ValueError("分组不存在")
            if new_group == group:
                return {"project": project, "group": new_group, "moved_count": 0}
            target = self._group_dir(project, new_group) / "group.json"
            if target.exists() and not json.loads(target.read_text(encoding="utf-8")).get("renamed_to"):
                raise ValueError("目标分组已存在")
            files = {target: json.dumps({"project": project, "group": new_group, "public": bool(row[0])}, ensure_ascii=False),
                     self._group_dir(project, group) / "group.json": json.dumps(
                         {"project": project, "group": group, "public": False, "renamed_to": new_group}, ensure_ascii=False)}
            count = 0
            for item in db.execute("SELECT metadata, markdown FROM entries WHERE project=? AND group_name=?", (project, group)):
                metadata = json.loads(item["metadata"])
                metadata["group"] = new_group
                path, content = self._revision_file(metadata, item["markdown"])
                files[path] = content
                count += 1
            self._commit_batch(db, files)
            return {"project": project, "group": new_group, "moved_count": count}

    def merge_memories(self, memory_ids, expected_versions, title, markdown, status="documented",
                       applicability=None, public_groups=None):
        ids, versions = self._memory_selection(memory_ids, expected_versions)
        title, markdown = _label(title, "title", 512), _markdown(markdown)
        if status not in ("draft", "documented", "verified"):
            raise ValueError("合并记忆的状态无效")
        with self._database(write=True) as db:
            sources = self._selected_memories(db, ids, versions)
            first = sources[0][0]
            if len({(meta["project"], meta["group"]) for meta, _ in sources}) != 1:
                raise ValueError("合并记忆必须属于同一项目和分组")
            if any(meta.get("conflicts") for meta, _ in sources):
                raise ValueError("请先复核冲突，再合并记忆")
            if status == "verified" and any(meta["status"] != "verified" or self._stale(db, meta, {})
                                            or self._source_unavailable(db, meta) for meta, _ in sources):
                raise ValueError("合并为已验证记忆需要全部来源仍有效且已验证")
            citations = []
            evidence = []
            aliases = []
            for metadata, _ in sources:
                citations.extend(c for c in metadata["citations"] if c not in citations)
                evidence.extend(e for e in metadata.get("evidence", []) if e not in evidence)
                aliases.extend(a for a in metadata.get("aliases", []) if a not in aliases)
            aliases = _strings(aliases, "aliases")
            if len(evidence) > 64:
                raise ValueError("合并后 evidence 超过 64 项，请减少本次合并的记忆数量")
            if applicability is None:
                applicability = first.get("applicability", {})
                if any(meta.get("applicability", {}) != applicability for meta, _ in sources):
                    raise ValueError("来源记忆的适用条件不同，请明确填写合并后的 applicability")
            if public_groups is None:
                public_groups = []
                for meta, _ in sources:
                    for scope in meta.get("public_groups", []):
                        if scope not in public_groups:
                            public_groups.append(scope)
            if status == "verified" and not evidence:
                raise ValueError("已验证的合并记忆需要验证证据")
            citations, hashes = self._citations(db, first["project"], citations, status, public_groups)
            item_id = uuid.uuid4().hex
            metadata = {"kind": "memory", "memory_id": item_id, "project": first["project"], "group": first["group"],
                        "version": 0, "title": title, "status": status, "citations": citations,
                        "citation_hashes": hashes, "evidence": evidence, "aliases": aliases,
                        "applicability": _applicability(applicability), "public_groups": public_groups or [],
                        "merged_from": [self._public(meta)["artifact"] for meta, _ in sources]}
            path, content = self._revision_file(metadata, markdown)
            files = {path: content}
            for old, body in sources:
                old["status"] = "archived"
                old["merged_into"] = f"relay:memory:{item_id}:1"
                path, content = self._revision_file(old, body)
                files[path] = content
            self._commit_batch(db, files)
            return self._memory(db, metadata, markdown, 1)

    @staticmethod
    def _memory_selection(memory_ids, expected_versions):
        if not isinstance(memory_ids, list) or not 2 <= len(memory_ids) <= 32:
            raise ValueError("memory_ids 必须包含 2 至 32 个记忆")
        ids = [_identifier(item, "memory_id") for item in memory_ids]
        if len(set(ids)) != len(ids):
            raise ValueError("memory_ids 不能重复")
        if not isinstance(expected_versions, list) or len(expected_versions) != len(ids):
            raise ValueError("expected_versions 必须与 memory_ids 逐项对应")
        return ids, [_version(item) for item in expected_versions]

    def _selected_memories(self, db, ids, versions):
        sources = []
        for item_id, expected in zip(ids, versions):
            metadata, body, latest = self._resolve(db, "memory", item_id)
            if latest != expected:
                raise ValueError("记忆版本冲突，请重新读取全部待处理记忆")
            sources.append((metadata, body))
        return sources

    def review_memory_conflict(self, memory_ids, expected_versions, reason, resolved=False):
        ids, versions = self._memory_selection(memory_ids, expected_versions)
        reason = _label(reason, "reason", 4096)
        if type(resolved) is not bool:
            raise ValueError("resolved 必须是布尔值")
        with self._database(write=True) as db:
            sources = self._selected_memories(db, ids, versions)
            files = {}
            for metadata, body in sources:
                others = [item for item in ids if item != metadata["memory_id"]]
                conflicts = set(metadata.get("conflicts", []))
                if resolved:
                    if not conflicts.intersection(others):
                        raise ValueError("所选记忆之间没有待复核冲突")
                    conflicts.difference_update(others)
                else:
                    conflicts.update(others)
                metadata["conflicts"] = sorted(conflicts)
                history = metadata.setdefault("review_history", [])
                history.append({"action": "resolved" if resolved else "flagged", "reason": reason,
                                "related_memories": others, "reviewed_versions": dict(zip(ids, versions)),
                                "at": datetime.now(timezone.utc).isoformat()})
                path, content = self._revision_file(metadata, body)
                files[path] = content
            self._commit_batch(db, files)
            return {"memories": [self._memory(db, meta, body, meta["version"]) for meta, body in sources]}

    def review_queue(self, project, groups, public_groups=None, limit=100, offset=0):
        # Search filters before pagination so every pending item remains reachable.
        return self.search(project, groups, kind="memory", include_inactive=True, limit=limit,
                           offset=offset, public_groups=public_groups, review_only=True)

    def search(self, project, groups, query="", kind="all", include_inactive=False, limit=20, offset=0,
               public_groups=None, review_only=False):
        project = _label(project, "project", 128)
        if not isinstance(groups, list) or not 1 <= len(groups) <= 32:
            raise ValueError("groups 必须包含 1 至 32 个分组")
        groups = [_label(group, "group", 128) for group in groups]
        if len(set(groups)) != len(groups):
            raise ValueError("groups 不能包含重复分组")
        query = _label(query, "query", 512, allow_empty=True)
        if kind not in ("all", "document", "memory") or type(include_inactive) is not bool:
            raise ValueError("无效的 kind 或 include_inactive")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit 必须在 1 至 100 之间")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset 必须是非负整数")
        if type(review_only) is not bool:
            raise ValueError("review_only 必须是布尔值")
        terms = list(dict.fromkeys(query.casefold().split()))
        with self._database() as db:
            public = self._public_scopes(db, public_groups)
            scopes = list(dict.fromkeys([(project, group) for group in groups] + public))
            where = " OR ".join("(project=? AND group_name=?)" for _ in scopes)
            sql = f"SELECT * FROM entries WHERE ({where})"
            params = [value for scope in scopes for value in scope]
            if kind != "all":
                sql += " AND kind=?"
                params.append(kind)
            sql += " ORDER BY kind DESC, created_at DESC, item_id"
            concepts = self._query_concepts(project, query)
            cache = {}
            ranked = []
            for row in db.execute(sql, params):
                metadata = json.loads(row["metadata"])
                summary = self._public(metadata)
                review = False
                if metadata["kind"] == "memory":
                    summary["stale"] = self._stale(db, metadata, cache)
                    summary["source_unavailable"] = self._source_unavailable(db, metadata)
                    review = summary["stale"] or summary["source_unavailable"] or bool(metadata.get("conflicts"))
                    summary["needs_review"] = review
                    if not include_inactive and (metadata["status"] in ("archived", "draft") or review):
                        continue
                elif not include_inactive and metadata.get("archived"):
                    continue
                if review_only and (not review or metadata.get("status") == "archived"):
                    continue
                score = self._match_score(query.casefold(), terms, concepts, row["search_text"], row["title_key"])
                if score is None:
                    continue
                summary.pop("citations", None)
                summary.pop("evidence", None)
                summary["snippet"] = _excerpt(row["markdown"], terms)
                ranked.append((score, summary))
            ranked.sort(key=lambda item: item[0], reverse=True)
            results = [entry for _, entry in ranked[offset:offset + limit]]
            next_offset = offset + limit if len(ranked) > offset + limit else None
        return {"results": results, "next_offset": next_offset}

    def set_search_aliases(self, project, aliases):
        project = _label(project, "project", 128)
        if not isinstance(aliases, dict) or len(aliases) > 128:
            raise ValueError("aliases 必须是最多 128 个关键词的字典")
        normalized = {_label(key, "alias", 128).casefold(): _strings(value, "aliases", 32)
                      for key, value in aliases.items()}
        with self._database(write=True) as db:
            path = self.directory / "settings" / f"{_folder(project)}.json"
            self._commit_batch(db, {path: json.dumps({"project": project, "aliases": normalized}, ensure_ascii=False)})
        return {"project": project, "aliases": normalized}

    def _query_concepts(self, project, query):
        aliases = dict(_SEARCH_ALIASES)
        path = self.directory / "settings" / f"{_folder(project)}.json"
        if path.is_file():
            aliases.update(json.loads(path.read_text(encoding="utf-8"))["aliases"])
        dictionary = {}
        for key, values in aliases.items():
            variants = list(dict.fromkeys([key.casefold(), *[value.casefold() for value in values]]))
            for variant in variants:
                dictionary[variant] = variants
        words = sorted(dictionary, key=len, reverse=True)
        concepts = []
        for term in query.casefold().split():
            if term in dictionary:
                concepts.append(dictionary[term])
                continue
            if not re.search(r"[\u3400-\u9fff]", term):
                concepts.append([term])
                continue
            remaining = _QUESTION_WORDS.sub(" ", term)
            while remaining.strip():
                remaining = remaining.lstrip()
                match = next((word for word in words if remaining.startswith(word)), None)
                if match:
                    concepts.append(dictionary[match])
                    remaining = remaining[len(match):]
                    continue
                # Preserve unknown technical words in two-character tokens. A
                # final single Chinese character alone adds no retrieval signal.
                chunk = remaining[:2]
                if len(chunk.strip()) == 2:
                    concepts.append([chunk])
                remaining = remaining[2:]
        return concepts

    @staticmethod
    def _match_score(query, terms, concepts, searchable, title):
        if not query:
            return 0
        if all(term in searchable for term in terms):
            return 100 + (100 if query in title else 0) + sum(5 for term in terms if term in title)
        if not concepts:
            return None
        matched = [variants for variants in concepts if any(value in searchable for value in variants)]
        if len(matched) != len(concepts):
            return None
        return 30 + sum(5 for variants in matched if any(value in title for value in variants))

    def backup_bytes(self, project=None, groups=None):
        if project is not None:
            project = _label(project, "project", 128)
        if groups is not None:
            groups = _strings(groups, "groups", 32)
            if not project or not groups:
                raise ValueError("按分组备份必须指定项目和非空分组")
        with self._database() as db:
            selection = "SELECT kind, item_id FROM entries"
            params = []
            if project:
                selection += " WHERE project=?"
                params.append(project)
                if groups:
                    selection += " AND group_name IN (" + ",".join("?" for _ in groups) + ")"
                    params.extend(groups)
            selected = {(row[0], row[1]) for row in db.execute(selection, params)}
            files = {}
            scopes = set()
            # Include both sides of a merge/conflict audit so exported provenance
            # remains readable after restoring to an otherwise empty library.
            queue = list(selected)
            while queue:
                kind, item_id = queue.pop()
                for row in db.execute("SELECT path FROM revisions WHERE kind=? AND item_id=? ORDER BY version", (kind, item_id)):
                    path = self.directory / row[0]
                    content = path.read_bytes()
                    files[path.relative_to(self.directory).as_posix()] = content
                    metadata, _ = _load_file(path)
                    scopes.add((metadata["project"], metadata["group"]))
                    for citation in metadata.get("citations", []):
                        dependency = ("document", citation["document_id"])
                        if dependency not in selected:
                            selected.add(dependency)
                            queue.append(dependency)
                    related = list(metadata.get("conflicts", []))
                    for review in metadata.get("review_history", []):
                        related.extend(review.get("related_memories", []))
                    references = metadata.get("merged_from", []) + ([metadata["merged_into"]] if metadata.get("merged_into") else [])
                    related.extend(reference.split(":")[2] for reference in references)
                    for related_id in related:
                        dependency = ("memory", related_id)
                        if dependency not in selected and self._row(db, *dependency):
                            selected.add(dependency)
                            queue.append(dependency)
            for row in db.execute("SELECT project, group_name FROM knowledge_groups"):
                if project is None or (row[0] == project and (groups is None or row[1] in groups)):
                    scopes.add((row[0], row[1]))
            for owner, group in scopes:
                path = self._group_dir(owner, group) / "group.json"
                if path.exists():
                    files[path.relative_to(self.directory).as_posix()] = path.read_bytes()
            for owner in {scope[0] for scope in scopes}:
                path = self.directory / "settings" / f"{_folder(owner)}.json"
                if path.exists():
                    files[path.relative_to(self.directory).as_posix()] = path.read_bytes()
            manifest = {"format": "relay-library-v1", "created_at": datetime.now(timezone.utc).isoformat(),
                        "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
                                  for name, content in files.items()}}
            manifest_data = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            if len(files) >= 20000 or sum(len(content) for content in files.values()) + len(manifest_data) > 64 * 1024 * 1024:
                raise ValueError("备份超过单包 64 MiB 或 20000 文件限制，请按分组导出")
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", manifest_data)
                for name, content in files.items():
                    archive.writestr(name, content)
            return output.getvalue()

    def backup_library(self, destination, project=None, groups=None):
        if not isinstance(destination, str) or not destination.strip():
            raise ValueError("destination 必须是 ZIP 文件路径")
        path = Path(destination).resolve()
        if path.suffix.casefold() != ".zip":
            raise ValueError("destination 必须使用 .zip 扩展名")
        if path.is_relative_to(self.directory.resolve()) and not path.is_relative_to((self.directory / "exports").resolve()):
            raise ValueError("知识库内的备份请保存到 exports 子目录")
        if path.exists():
            raise ValueError("备份目标已存在，请使用新文件名")
        content = self.backup_bytes(project, groups)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents another writer's backup from being overwritten.
        with path.open("xb") as output:
            output.write(content)
        return {"path": str(path), "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}

    def export_group(self, project, group, destination):
        project, group = _scope(project, group)
        return self.backup_library(destination, project=project, groups=[group])

    def _inspect_archive(self, data):
        if not isinstance(data, bytes) or len(data) > 64 * 1024 * 1024:
            raise ValueError("备份 ZIP 不能超过 64 MiB")
        files = {}
        snapshots = {}
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = archive.infolist()
                names = [member.filename for member in members]
                if (len(names) > 20000 or len({name.casefold() for name in names}) != len(names)
                        or "manifest.json" not in names):
                    raise ValueError("备份文件重复、过多或缺少 manifest.json")
                if sum(member.file_size for member in members) > 64 * 1024 * 1024:
                    raise ValueError("备份解压内容不能超过 64 MiB")
                for member in members:
                    if member.is_dir() or (member.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError("备份不允许目录项或符号链接")
                    self._safe_library_path(member.filename)
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                if not isinstance(manifest, dict) or manifest.get("format") != "relay-library-v1":
                    raise ValueError("不支持的备份格式")
                inventory = manifest.get("files")
                if not isinstance(inventory, dict) or set(inventory) != set(names) - {"manifest.json"}:
                    raise ValueError("备份清单与文件集合不一致")
                for name, expected in inventory.items():
                    raw = archive.read(name)
                    if (not isinstance(expected, dict) or expected.get("bytes") != len(raw)
                            or expected.get("sha256") != hashlib.sha256(raw).hexdigest()):
                        raise ValueError("备份文件哈希或长度校验失败")
                    content = raw.decode("utf-8")
                    path = self._safe_library_path(name)
                    if name.endswith("/group.json"):
                        metadata = json.loads(content)
                        owner, group = _scope(metadata["project"], metadata["group"])
                        if path != self._group_dir(owner, group) / "group.json":
                            raise ValueError("备份分组路径不一致")
                        if "public" in metadata and type(metadata["public"]) is not bool:
                            raise ValueError("备份分组 public 无效")
                    elif name.endswith(".md"):
                        header, separator, body = content.partition("\n---\n")
                        if not header.startswith("---\n") or not separator:
                            raise ValueError("备份快照缺少元数据")
                        metadata = json.loads(header[4:])
                        if not isinstance(metadata, dict):
                            raise ValueError("备份快照元数据必须是对象")
                        if metadata.get("sha256") != _sha(body) or self._snapshot_path(metadata) != path:
                            raise ValueError("备份快照哈希或路径不一致")
                        self._validate_snapshot(metadata, body)
                        key = (metadata["kind"], metadata[f"{metadata['kind']}_id"], metadata["version"])
                        if key in snapshots:
                            raise ValueError("备份包含重复条目版本")
                        snapshots[key] = (metadata, body, name)
                    elif name.startswith("settings/") and name.endswith(".json"):
                        metadata = json.loads(content)
                        owner = _label(metadata["project"], "project", 128)
                        if path != self.directory / "settings" / f"{_folder(owner)}.json":
                            raise ValueError("备份检索配置路径不一致")
                        aliases = metadata["aliases"]
                        if not isinstance(aliases, dict) or len(aliases) > 128:
                            raise ValueError("备份别名配置无效")
                        for key, values in aliases.items():
                            _label(key, "alias", 128)
                            _strings(values, "aliases", 32)
                    else:
                        raise ValueError("备份包含非知识库文件")
                    files[path] = content
        except (zipfile.BadZipFile, KeyError, TypeError, UnicodeError, json.JSONDecodeError, RuntimeError, AttributeError) as exc:
            raise ValueError(f"备份格式或内容无效: {exc}") from exc
        return files, snapshots

    @staticmethod
    def _validate_snapshot(metadata, markdown):
        _markdown(markdown)
        _label(metadata["title"], "title", 512)
        _label(metadata["created_at"], "created_at", 128)
        _strings(metadata.get("aliases"), "aliases")
        if metadata["kind"] == "document":
            _label(metadata["source_key"], "source_key", 4096)
            if "source_url" in metadata:
                source_url = _label(metadata["source_url"], "source_url", 4096)
                parsed = urlsplit(source_url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                    raise ValueError("备份来源链接无效")
            if "archived" in metadata and type(metadata["archived"]) is not bool:
                raise ValueError("备份文档归档标记无效")
            return
        if metadata["status"] not in MEMORY_STATUSES:
            raise ValueError("备份记忆状态无效")
        citations, hashes = metadata["citations"], metadata["citation_hashes"]
        if not isinstance(citations, list) or not isinstance(hashes, list) or len(citations) > 64 or len(citations) != len(hashes):
            raise ValueError("备份引用及哈希无效")
        if metadata["status"] in ("documented", "verified") and not citations:
            raise ValueError("备份有出处的记忆缺少引用")
        evidence = metadata.get("evidence", [])
        if not isinstance(evidence, list) or len(evidence) > 64:
            raise ValueError("备份证据无效")
        for item in evidence:
            _label(item, "evidence", 4096)
        if metadata["status"] == "verified" and not evidence:
            raise ValueError("备份已验证记忆缺少证据")
        _applicability(metadata.get("applicability"))
        scopes = metadata.get("public_groups", [])
        if not isinstance(scopes, list) or len(scopes) > 32:
            raise ValueError("备份公开组选择无效")
        for scope in scopes:
            if not isinstance(scope, dict) or set(scope) != {"project", "group"}:
                raise ValueError("备份公开组选择无效")
            _scope(scope["project"], scope["group"])
        conflicts = metadata.get("conflicts", [])
        if not isinstance(conflicts, list) or len(conflicts) > 1024:
            raise ValueError("备份冲突记录无效")
        for item_id in conflicts:
            _identifier(item_id, "memory_id")
        for reference in metadata.get("merged_from", []) + ([metadata["merged_into"]] if metadata.get("merged_into") else []):
            if not isinstance(reference, str) or not re.fullmatch(r"relay:memory:[0-9a-f]{32}:[1-9][0-9]*", reference):
                raise ValueError("备份合并来源引用无效")
        history = metadata.get("review_history", [])
        if not isinstance(history, list):
            raise ValueError("备份复核历史无效")
        for review in history:
            if not isinstance(review, dict) or review.get("action") not in ("flagged", "resolved"):
                raise ValueError("备份复核历史无效")
            _label(review.get("reason"), "reason", 4096)
            _label(review.get("at"), "at", 128)
            related = review.get("related_memories")
            if not isinstance(related, list) or len(related) > 31:
                raise ValueError("备份关联记忆无效")
            for item_id in related:
                _identifier(item_id, "memory_id")
        for citation, digest in zip(citations, hashes):
            if not isinstance(citation, dict) or set(citation) - {"document_id", "version", "section"}:
                raise ValueError("备份引用无效")
            _identifier(citation["document_id"], "document_id")
            _version(citation["version"])
            if not isinstance(citation.get("section", ""), str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("备份引用小节或哈希无效")

    def restore_bytes(self, data, dry_run=True):
        if type(dry_run) is not bool:
            raise ValueError("dry_run 必须是布尔值")
        files, snapshots = self._inspect_archive(data)
        with self._database(write=not dry_run) as db:
            for path, content in files.items():
                if path.exists() and path.read_text(encoding="utf-8") != content:
                    raise ValueError("恢复目标已有不同内容，未写入任何文件")
            owners = {}
            latest = {}
            for row in db.execute("SELECT kind, item_id, metadata FROM entries"):
                metadata = json.loads(row["metadata"])
                key = row["kind"], row["item_id"]
                owners[key] = metadata["project"]
                latest[key] = metadata
            for (kind, item_id, version), (metadata, body, name) in snapshots.items():
                key = kind, item_id
                if key in owners and owners[key] != metadata["project"]:
                    raise ValueError("备份条目不能跨项目更改身份")
                owners[key] = metadata["project"]
                if key not in latest or latest[key]["version"] < version:
                    latest[key] = metadata
                group_path = self._group_dir(metadata["project"], metadata["group"]) / "group.json"
                if group_path not in files and not group_path.is_file():
                    raise ValueError("备份快照缺少分组元数据")
                current = db.execute("SELECT path FROM revisions WHERE kind=? AND item_id=? AND version=?",
                                     (kind, item_id, version)).fetchone()
                if current and Path(current[0]).as_posix() != name:
                    raise ValueError("恢复条目版本与现有快照冲突")
                for citation, digest in zip(metadata.get("citations", []), metadata.get("citation_hashes", [])):
                    source = snapshots.get(("document", citation["document_id"], citation["version"]))
                    source_body = source[1] if source else self._resolve(db, "document", citation["document_id"], citation["version"])[1]
                    sections = _sections(source_body)
                    section = citation.get("section", "")
                    if section and section not in sections:
                        raise ValueError("恢复记忆引用的小节不存在")
                    start, end = sections[section] if section else (0, len(source_body))
                    if _sha(source_body[start:end]) != digest:
                        raise ValueError("恢复记忆引用的证据哈希不一致")
            source_keys = {}
            for (kind, item_id), metadata in latest.items():
                group_path = self._group_dir(metadata["project"], metadata["group"]) / "group.json"
                group_text = files.get(group_path)
                if group_text is None and group_path.is_file():
                    group_text = group_path.read_text(encoding="utf-8")
                if group_text is not None and json.loads(group_text).get("renamed_to"):
                    raise ValueError("最新条目不能位于已改名的旧分组")
                if kind == "document":
                    identity = metadata["project"], metadata["group"], metadata["source_key"]
                    if identity in source_keys and source_keys[identity] != item_id:
                        raise ValueError("恢复会造成同一分组来源重复")
                    source_keys[identity] = item_id
            items = {(kind, item_id) for kind, item_id, _ in snapshots}
            for kind, item_id in items:
                versions = {version for entry_kind, entry_id, version in snapshots if (entry_kind, entry_id) == (kind, item_id)}
                versions.update(row[0] for row in db.execute("SELECT version FROM revisions WHERE kind=? AND item_id=?", (kind, item_id)))
                if len(versions) != max(versions):
                    raise ValueError("恢复备份缺少历史版本")
            new_files = {path: content for path, content in files.items() if not path.exists()}
            if not dry_run and new_files:
                self._commit_batch(db, new_files)
            return {"valid": True, "dry_run": dry_run, "file_count": len(files), "new_file_count": len(new_files),
                    "item_count": len(items), "restored": not dry_run}

    def restore_library(self, archive_path, dry_run=True):
        if not isinstance(archive_path, str) or not archive_path.strip():
            raise ValueError("archive_path 必须是 ZIP 文件路径")
        path = Path(archive_path)
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("备份 ZIP 不能超过 64 MiB")
        return self.restore_bytes(path.read_bytes(), dry_run=dry_run)
