"""Git worktree and test execution adapters with durable evidence."""

import json
from pathlib import Path
import shutil
import uuid

from .evidence import file_hash, run_command
from .locking import StateLock


class DevelopmentTools:
    def __init__(self, evidence):
        self.evidence = evidence
        self.directory = evidence.engine.state_dir / "development"
        self.lock = StateLock(self.directory)

    @staticmethod
    def _git(repository, *args, check=True):
        path = Path(repository).resolve()
        result = run_command(["git", "-C", str(path), *args], timeout=120)
        if check and result["exit_code"] != 0:
            raise ValueError(result["stderr"] or "Git 命令失败")
        return result

    def _registry(self):
        path = self.directory / "worktrees.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def _save_registry(self, records):
        path = self.directory / "worktrees.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def manage_worktree(self, action, repository, path=None, base="HEAD", branch=None,
                        session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        repository = self._git(repository, "rev-parse", "--show-toplevel")["stdout"].strip()
        if action == "list":
            return {"repository": repository, "worktrees": self._git(repository, "worktree", "list", "--porcelain")["stdout"]}
        if action not in ("create", "remove") or not path or not Path(path).is_absolute():
            raise ValueError("action 为 create/list/remove，创建和清理需绝对 path")
        target = Path(path).resolve()
        if target == Path(repository).resolve() or target in Path(repository).resolve().parents:
            raise ValueError("worktree 路径不能覆盖主仓库或其父目录")
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.lock:
            records = self._registry()
            if action == "create":
                if target.exists():
                    raise ValueError("worktree 目标路径已存在")
                branch = branch or "relay/" + uuid.uuid4().hex[:12]
                self._git(repository, "check-ref-format", "--branch", branch)
                commit = self._git(repository, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")["stdout"].strip()
                # Record intent before git mutates state so an interrupted create remains discoverable.
                records[str(target)] = {"repository": repository, "branch": branch, "base_commit": commit,
                                        "session_id": session_id, "step_id": step_id, "state": "creating"}
                self._save_registry(records)
                result = self._git(repository, "worktree", "add", "-b", branch, "--", str(target), commit, check=False)
                records[str(target)]["state"] = "created" if result["exit_code"] == 0 else "failed"
                self._save_registry(records)
            else:
                record = records.get(str(target))
                if not record or Path(record["repository"]).resolve() != Path(repository).resolve():
                    raise ValueError("只能清理由 Relay 登记的 worktree")
                if self._git(str(target), "status", "--porcelain")["stdout"].strip():
                    raise ValueError("worktree 有未提交文件，请先处理后再清理")
                # Keep the branch so commits remain reachable after removing its checkout.
                result = self._git(repository, "worktree", "remove", "--", str(target), check=False)
                if result["exit_code"] == 0:
                    records[str(target)]["state"] = "removed"
                    self._save_registry(records)
            return self.evidence.save("worktree", f"{action} worktree", result,
                                      session_id=session_id, step_id=step_id)

    def capture_code_diff(self, repository, base="HEAD", session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        repository = self._git(repository, "rev-parse", "--show-toplevel")["stdout"].strip()
        commit = self._git(repository, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")["stdout"].strip()
        head = self._git(repository, "rev-parse", "HEAD")["stdout"].strip()
        diff = self._git(repository, "diff", "--no-ext-diff", "--no-textconv", "--binary", commit, "--")
        status = self._git(repository, "status", "--porcelain=v1")["stdout"]
        untracked = self._git(repository, "ls-files", "--others", "--exclude-standard", "-z")["stdout"].split("\0")
        files = {"changes.patch": diff["stdout"], "status.txt": status}
        manifest = []
        for index, name in enumerate(filter(None, untracked)):
            path = Path(repository) / name
            if path.is_file() and not path.is_symlink():
                archived = None
                if path.stat().st_size <= 2 * 1024 * 1024 and index < 100:
                    archived = f"untracked-{index}.bin"
                    files[archived] = path.read_bytes()
                manifest.append({"path": name, "sha256": file_hash(path), "file": archived})
        return self.evidence.save("code_diff", "代码变更", {"repository": repository,
            "base_commit": commit, "head": head, "untracked": manifest, "truncated": diff["truncated"]},
            files, session_id, step_id)

    def run_tests(self, command, cwd, timeout=300, session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        result = run_command(command, cwd, timeout)
        files = {"stdout.log": result.pop("stdout"), "stderr.log": result.pop("stderr")}
        git = self._git(cwd, "rev-parse", "HEAD", check=False) if shutil.which("git") else None
        if git and git["exit_code"] == 0:
            result["commit"] = git["stdout"].strip()
            result["dirty"] = bool(self._git(cwd, "status", "--porcelain")["stdout"].strip())
        return self.evidence.save("test_run", "测试执行", result, files, session_id, step_id)

    def tool_environment(self):
        probes = {"git": ["--version"], "node": ["--version"], "python": ["--version"],
                  "adb": ["version"], "jadx": ["--version"], "frida": ["--version"],
                  "aapt2": ["version"], "readelf": ["--version"], "nm": ["--version"],
                  "otool": ["-h"], "pdftotext": ["-v"]}
        results = {}
        for name, args in probes.items():
            executable = shutil.which(name)
            if executable:
                try:
                    run = run_command([name, *args], timeout=10)
                    results[name] = {"available": True, "executable": executable,
                                     "exit_code": run["exit_code"], "version": (run["stdout"] or run["stderr"])[:1000]}
                except (OSError, ValueError) as exc:
                    results[name] = {"available": True, "error": str(exc)}
            else:
                results[name] = {"available": False}
        return {"tools": results}
