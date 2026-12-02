#!/usr/bin/env python3
"""Install one shared Relay skill and register selected local MCP clients.

Only the explicit update command downloads the official repository. Use --home
to exercise the complete lifecycle in an isolated home.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from handoff_mcp.locking import StateLock  # noqa: E402

NAME = "relay-mcp"
REPOSITORY = "https://github.com/ice-a/fde-tools-relay-mcp-agent.git"
CLIENTS = ("codex", "claude", "cursor", "workbuddy", "generic")
ROOT_FILES = ("server_entry.py", "README.md", "INSTALL.md", "SKILL.md", "AGENTS.md",
              "CLAUDE.md", "mcp.json.example", "LICENSE", "LICENSE.md")
SOURCE_DIRS = ("handoff_mcp", "scripts", "references", "agents")
EXTENSIONS = {".py", ".md", ".yaml", ".yml", ".html", ".css", ".js", ".json"}
MISSING = object()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ValueError(f"拒绝改写符号链接: {path}")
    return path.read_bytes() if path.exists() else None


def read_json(path: Path) -> dict:
    raw = read_bytes(path)
    if raw is None:
        return {}
    try:
        value = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"JSON 配置无法解析，未覆盖: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON 顶层必须是对象: {path}")
    return value


def encoded(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_bytes(path: Path, data: bytes, *, expected=MISSING, backup=False) -> bool:
    current = read_bytes(path)
    if expected is not MISSING and current != expected:
        raise ValueError(f"文件在检查后发生变化，请重新运行: {path}")
    if current == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if current is not None else 0o600
    if backup and current is not None:
        backup_path = path.with_name(path.name + ".relay-backup-" + uuid.uuid4().hex[:12])
        with backup_path.open("xb") as handle:
            handle.write(current)
        os.chmod(backup_path, mode)
    fd, temporary = tempfile.mkstemp(prefix=".relay-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        if path.suffix == ".py" and current is not None and len(current) == len(data):
            # Timestamp-based pyc caches use whole seconds and file size. Fast upgrades
            # with an equal-length version string must invalidate the previous bytecode.
            seconds = int(os.stat(temporary).st_mtime)
            if seconds == int(path.stat().st_mtime):
                os.utime(temporary, (seconds - 1, seconds - 1))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def run_codex(config: Path, *arguments: str):
    command = shutil.which("codex")
    if not command:
        raise ValueError("未找到 codex CLI；先安装 Codex，或用 --client generic 导出配置。")
    config.parent.mkdir(parents=True, exist_ok=True)
    # Let the host's TOML parser preserve unrelated configuration and settings.
    environment = {**os.environ, "CODEX_HOME": str(config.parent), "PYTHONUTF8": "1"}
    result = subprocess.run([command, "mcp", *arguments], env=environment,
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    if result.returncode:
        raise ValueError(f"codex mcp {arguments[0]} 失败（退出码 {result.returncode}）；"
                         "请检查该客户端的配置和 CLI 版本。")
    return result


def current_entry(client: str, config: Path) -> dict | None:
    if client == "codex":
        # list validates existing TOML; unlike get, an absent entry is not an error.
        result = run_codex(config, "list", "--json")
        try:
            rows = json.loads(result.stdout)
        except ValueError as exc:
            raise ValueError("codex mcp list --json 未返回合法 JSON") from exc
        if not isinstance(rows, list):
            raise ValueError("不支持的 codex mcp list 输出；未修改配置")
        for row in rows:
            if row.get("name") == NAME:
                entry = row.get("transport")
                if not isinstance(entry, dict):
                    raise ValueError("不支持的 Codex server 结构；未修改配置")
                return entry
        return None
    data = read_json(config)
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"mcpServers 必须是对象: {config}")
    entry = servers.get(NAME)
    if entry is not None and not isinstance(entry, dict):
        raise ValueError(f"{NAME} 配置必须是对象: {config}")
    return entry


def matches(current: dict | None, wanted: dict) -> bool:
    if not current or current.get("command") != wanted["command"]:
        return False
    if current.get("args", []) != wanted["args"]:
        return False
    environment = current.get("env") or {}
    return (isinstance(environment, dict)
            and all(environment.get(k) == v for k, v in wanted["env"].items())
            and current.get("type", "stdio") == "stdio")


def config_path(client: str, home: Path, agents: Path, *, isolated=False) -> Path:
    if client == "codex":
        root = home / ".codex"
        if not isolated and os.getenv("CODEX_HOME"):
            root = Path(os.environ["CODEX_HOME"]).expanduser()
        return root / "config.toml"
    if client == "claude":
        return home / ".claude.json"
    if client in ("cursor", "workbuddy"):
        return home / ("." + client) / "mcp.json"
    return agents / "relay-mcp" / "clients" / "generic.mcp.json"


def bridge_path(client: str, home: Path) -> Path | None:
    if client in ("claude", "cursor", "workbuddy"):
        return home / ("." + client) / "skills" / NAME / "SKILL.md"
    return None


def bridge_content(skill: Path) -> bytes:
    return ("---\nname: relay-mcp\n"
            "description: 使用共享 Relay MCP 协调有明确边界的子代理或多客户端任务，记录进度和已知用量。\n"
            "---\n\n# Relay 共享技能入口\n\n"
            f"共享安装根目录是 `{skill}`，本目录仅为客户端发现入口。\n\n"
            f"先读取 `{skill / 'SKILL.md'}`，按任务需要读取该目录下的 references。\n"
            "解析相对路径时使用共享安装根目录，不要使用当前入口目录。\n"
            "同时遵守目标项目自己的指引。单客户端使用宿主原生子代理；"
            "Relay 不负责创建子代理，也不提供跨厂商模型自动路由。\n").encode("utf-8")


def source_files(source: Path) -> dict[str, bytes]:
    files = {}
    for filename in ROOT_FILES:
        path = source / filename
        if path.is_file() and not path.is_symlink():
            files[filename] = path.read_bytes()
    for dirname in SOURCE_DIRS:
        for path in (source / dirname).rglob("*"):
            relative = path.relative_to(source)
            if (path.is_file() and not path.is_symlink()
                    and "__pycache__" not in relative.parts
                    and path.suffix in EXTENSIONS and ".local." not in path.name):
                files[relative.as_posix()] = path.read_bytes()
    if "server_entry.py" not in files or "SKILL.md" not in files:
        raise ValueError(f"源目录缺少 server_entry.py 或 SKILL.md: {source}")
    return files


def validate_deployment(skill: Path, source: Path, files: dict, replace: bool) -> dict:
    marker = read_json(skill / ".relay-install.json")
    if skill != source and skill.exists() and any(skill.iterdir()) and not marker:
        raise ValueError(f"安装目录已有非本安装器管理的内容，未覆盖: {skill}")
    if marker and marker.get("schema") != 1:
        raise ValueError("不支持的共享安装清单版本")
    old_files = marker.get("files", {})
    if not isinstance(old_files, dict):
        raise ValueError("共享安装清单的 files 字段损坏")
    if skill != source:
        for name in set(files) | set(old_files):
            relative = Path(name)
            if relative.is_absolute() or relative.drive or ".." in relative.parts:
                raise ValueError("安装清单包含非法路径")
            current = read_bytes(skill / name)
            if current is None:
                continue
            owned = old_files.get(name) == digest(current)
            same = name in files and current == files[name]
            if not owned and not same and not replace:
                raise ValueError(f"已安装文件有本地改动，未覆盖: {skill / name}；"
                                 "检查后可使用 --replace（会备份）")
    return old_files


def deploy(skill: Path, source: Path, files: dict, old_files: dict, *, before=None) -> None:
    if skill != source:
        # A fresh interrupted copy remains recognizable and can be repaired.
        marker = skill / ".relay-install.json"
        if not marker.exists():
            write_bytes(marker, encoded({"schema": 1, "files": {
                name: digest(data) for name, data in files.items()}}))
        for name, data in files.items():
            path = skill / name
            current = read_bytes(path) if before is None else before[name]
            write_bytes(path, data, expected=current,
                        backup=current is not None and digest(current) != old_files.get(name))
        # Remove only obsolete, unmodified files recorded by this installer.
        for name, checksum in old_files.items():
            if name not in files:
                current = read_bytes(skill / name)
                if before is not None and current != before[name]:
                    raise ValueError(f"文件在检查后发生变化，请重新运行: {skill / name}")
                if current is not None and digest(current) == checksum:
                    (skill / name).unlink()
    write_bytes(skill / ".relay-install.json",
                encoded({"schema": 1, "files": {name: digest(data) for name, data in files.items()}}),
                expected=MISSING if before is None else before[".relay-install.json"])


def registration_plan(client: str, config: Path, home: Path, skill: Path,
                      entry: dict, previous: dict | None, replace: bool) -> dict:
    before = read_bytes(config)
    current = current_entry(client, config)
    same = matches(current, entry)
    if current is not None and not same and not replace:
        raise ValueError(f"已有不同的 {NAME} 配置，未覆盖: {config}；检查后可用 --replace")
    bridge = bridge_path(client, home)
    content = bridge_content(skill) if bridge else None
    old_bridge = read_bytes(bridge) if bridge else None
    if bridge and old_bridge not in (None, content):
        owned_bridge = previous and previous.get("bridge_sha256") == digest(old_bridge)
        if not owned_bridge and not replace:
            raise ValueError(f"已有不同的 Skill 入口，未覆盖: {bridge}")
    return {"client": client, "config": config, "before": before, "same": same,
            "entry": entry, "bridge": bridge, "bridge_content": content,
            "bridge_before": old_bridge}


def apply_registration(plan: dict) -> bool:
    config, client, entry = plan["config"], plan["client"], plan["entry"]
    if read_bytes(config) != plan["before"]:
        raise ValueError(f"客户端配置在检查后发生变化，请重新运行: {config}")
    if plan["same"]:
        return False
    if client == "codex":
        if plan["before"] is not None:
            backup = config.with_name(config.name + ".relay-backup-" + uuid.uuid4().hex[:12])
            write_bytes(backup, plan["before"])
        arguments = ["add", NAME]
        for key, value in entry["env"].items():
            arguments += ["--env", f"{key}={value}"]
        arguments += ["--", entry["command"], *entry["args"]]
        run_codex(config, *arguments)
    else:
        data = read_json(config)
        data.setdefault("mcpServers", {})[NAME] = entry
        write_bytes(config, encoded(data), expected=plan["before"], backup=True)
    return True


def locations(args) -> tuple[Path, Path, Path, Path]:
    home = (args.home or Path.home()).expanduser().resolve()
    agents = (args.agents_dir or home / ".agents").expanduser().resolve()
    return home, agents, agents / "skills" / NAME, agents / NAME / "install.json"


def target_configs(args, home: Path, agents: Path):
    clients = list(dict.fromkeys(args.client or ["generic"]))
    if args.config and len(clients) != 1:
        raise ValueError("--config 只能与一个 --client 一起使用")
    result = []
    for client in clients:
        path = args.config or config_path(client, home, agents, isolated=args.home is not None)
        path = path.expanduser().absolute()
        if client == "codex" and path.name != "config.toml":
            raise ValueError("Codex --config 的文件名必须是 config.toml")
        result.append((client, path))
    return result


def install(args) -> dict:
    home, agents, skill, registry_path = locations(args)
    source = args.source.expanduser().resolve()
    registry = read_json(registry_path)
    records = registry.setdefault("registrations", {})
    if not isinstance(records, dict):
        raise ValueError("安装记录的 registrations 字段损坏")
    state = (args.state_dir or os.getenv("HANDOFF_STATE_DIR") or registry.get("state_dir")
             or agents / NAME / "state")
    state = Path(state).expanduser().resolve()
    if records and registry.get("state_dir") != str(state):
        raise ValueError("已有客户端使用其他状态目录；请先解除注册后统一重装，避免拆分会话")
    entry = {"command": str(Path(sys.executable).resolve()),
             "args": [str(skill / "server_entry.py")],
             "env": {"HANDOFF_STATE_DIR": str(state), "PYTHONUTF8": "1"}}
    files = source_files(source)
    old_files = validate_deployment(skill, source, files, args.replace)
    plans = []
    for client, config in target_configs(args, home, agents):
        key = f"{client}:{config}"
        plans.append((key, registration_plan(client, config, home, skill, entry,
                                              records.get(key), args.replace)))
    deploy(skill, source, files, old_files)
    state.mkdir(parents=True, exist_ok=True)
    registry.update({"schema": 1, "skill_dir": str(skill), "state_dir": str(state)})
    write_bytes(registry_path, encoded(registry))
    outcomes = []
    for key, plan in plans:
        changed = apply_registration(plan)
        record = {"client": plan["client"], "config": str(plan["config"]), "entry": entry}
        # Persist each successful registration, even if a later client fails.
        records[key] = record
        write_bytes(registry_path, encoded(registry))
        if plan["bridge"]:
            changed |= write_bytes(plan["bridge"], plan["bridge_content"],
                                   expected=plan["bridge_before"], backup=True)
            record.update({"bridge": str(plan["bridge"]),
                           "bridge_sha256": digest(plan["bridge_content"])})
            write_bytes(registry_path, encoded(registry))
        outcomes.append({"client": plan["client"], "config": str(plan["config"]),
                         "changed": changed, "skill_entry": record.get("bridge", str(skill / "SKILL.md"))})
    return {"action": "install", "skill_dir": str(skill), "state_dir": str(state),
            "clients": outcomes, "dashboard_command": [entry["command"], *entry["args"],
                                                         "--dashboard", "--state-dir", str(state)],
            "next": "配置已写入；请运行 doctor。宿主可能需要确认或新建会话，尚不代表宿主已连接。"}


def uninstall(args) -> dict:
    home, agents, skill, registry_path = locations(args)
    registry = read_json(registry_path)
    records = registry.get("registrations", {})
    outcomes = []
    for client, config in target_configs(args, home, agents):
        key = f"{client}:{config}"
        record = records.get(key)
        if not record:
            outcomes.append({"client": client, "changed": False, "reason": "没有本安装器的注册记录"})
            continue
        before = read_bytes(config)
        current = current_entry(client, config)
        if current is not None and not matches(current, record["entry"]):
            raise ValueError(f"配置已被其他操作改写，保留而未移除: {config}")
        if current is not None:
            if client == "codex":
                if before is not None:
                    write_bytes(config.with_name(config.name + ".relay-backup-" + uuid.uuid4().hex[:12]), before)
                run_codex(config, "remove", NAME)
            else:
                data = read_json(config)
                del data["mcpServers"][NAME]
                write_bytes(config, encoded(data), expected=before, backup=True)
        bridge = Path(record["bridge"]) if record.get("bridge") else None
        kept_bridge = False
        if bridge and read_bytes(bridge) is not None:
            if digest(read_bytes(bridge)) == record.get("bridge_sha256"):
                bridge.unlink()
            else:
                kept_bridge = True
        del records[key]
        write_bytes(registry_path, encoded(registry))
        outcomes.append({"client": client, "changed": current is not None,
                         "modified_skill_entry_preserved": kept_bridge})
    return {"action": "uninstall", "clients": outcomes,
            "preserved": "共享 Skill、运行文件、状态数据和备份均保留；未删除会话。"}


def probe(entry: dict) -> dict:
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "relay-install-doctor", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "list_sessions", "arguments": {}}},
    ]
    result = subprocess.run([entry["command"], *entry["args"]],
                            input="".join(json.dumps(item) + "\n" for item in requests),
                            capture_output=True, text=True, encoding="utf-8", timeout=20,
                            cwd=Path(entry["args"][0]).parent.parent,
                            env={**os.environ, **entry["env"], "HANDOFF_BACKUP_MODE": "mock",
                                 "RELAY_DASHBOARD": "off"})
    try:
        replies = {item["id"]: item for line in result.stdout.splitlines()
                   if (item := json.loads(line)).get("id") is not None}
        valid = (result.returncode == 0 and all(i in replies and "error" not in replies[i] for i in (1, 2, 3))
                 and not replies[3]["result"].get("isError", False))
        tools = [tool["name"] for tool in replies[2]["result"]["tools"]]
        version = replies[1]["result"]["serverInfo"]["version"]
        valid = valid and isinstance(version, str) and {"claim_next_step", "update_step_progress", "list_sessions"}.issubset(tools)
    except (KeyError, TypeError, ValueError, AttributeError):
        valid, tools = False, []
    if not valid:
        raise ValueError("独立 MCP stdio 自检失败；没有验证宿主连接")
    return {"stdio_initialize": True, "version": version,
            "tools_count": len(tools), "list_sessions": True,
            "host_connection_verified": False}


def doctor(args) -> dict:
    home, agents, _, registry_path = locations(args)
    registry = read_json(registry_path)
    records = registry.get("registrations", {})
    outcomes = []
    for client, config in target_configs(args, home, agents):
        record = records.get(f"{client}:{config}")
        if not record:
            raise ValueError(f"没有 {client} 的安装记录，请先 install")
        current = current_entry(client, config)
        if not matches(current, record["entry"]):
            raise ValueError(f"客户端配置与安装记录不匹配: {config}")
        outcomes.append({"client": client, "config": str(config), "probe": probe(record["entry"])})
    return {"action": "doctor", "clients": outcomes,
            "next": "独立 stdio 自检通过；请在宿主内确认 relay-mcp 已连接，必要时重新打开会话。"}


def package_version(data: bytes) -> str:
    match = re.search(rb'^SERVER_VERSION\s*=\s*["\'](\d+\.\d+\.\d+)["\']\s*$', data, re.MULTILINE)
    if not match:
        raise ValueError("无法读取 Relay 的三段版本号")
    return match[1].decode("ascii")


def fetch_official(directory: Path) -> str:
    git = shutil.which("git")
    if not git:
        raise ValueError("更新需要 Git，或提供已下载的新源码目录 --source")
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    proc = subprocess.run([git, "clone", "--quiet", "--depth=1", "--branch", "main",
                           "--single-branch", REPOSITORY, str(directory)],
                          capture_output=True, timeout=45, env=environment)
    if proc.returncode:
        raise ValueError("无法下载官方 GitHub main，请检查网络，或使用 --source 指定新源码")
    return subprocess.check_output([git, "-C", str(directory), "rev-parse", "HEAD"],
                                   text=True, timeout=5).strip()


def update(args) -> dict:
    _, _, skill, registry_path = locations(args)
    registry = read_json(registry_path)
    records = registry.get("registrations", {})
    if (registry.get("schema") != 1 or registry.get("skill_dir") != str(skill)
            or not isinstance(records, dict) or not records or not (skill / ".relay-install.json").is_file()):
        raise ValueError("未找到统一安装器管理的有效注册，请先用 install 注册一个客户端")
    entries = {}
    clients = []
    for record in records.values():
        entry = record["entry"]
        if (entry["args"] != [str(skill / "server_entry.py")]
                or not Path(entry["command"]).is_absolute()
                or entry["env"].get("HANDOFF_STATE_DIR") != registry.get("state_dir")):
            raise ValueError("注册记录的运行入口或状态目录不一致，请先运行 doctor")
        # A shared package needs one probe per interpreter, even with multiple hosts.
        entries[entry["command"]] = entry
        clients.append(record["client"])

    with tempfile.TemporaryDirectory(prefix="relay-update-") as temporary:
        staging = Path(temporary).resolve()
        source = args.source.expanduser().resolve() if args.source else staging / "source"
        if source == skill or (source / ".relay-install.json").exists():
            raise ValueError("--source 应指向新版源码，不能使用已安装的副本")
        revision = None if args.source else fetch_official(source)
        files = source_files(source)
        version_file = "handoff_mcp/contracts.py"
        current = package_version((skill / version_file).read_bytes())
        available = package_version(files.get(version_file, b""))
        if tuple(map(int, available.split("."))) < tuple(map(int, current.split("."))):
            raise ValueError(f"更新源版本 {available} 低于已安装版本 {current}")
        old = validate_deployment(skill, source, files, False)
        before = {name: read_bytes(skill / name) for name in set(old) | set(files)}
        changed = {name for name, data in before.items() if data != files.get(name)}
        result = {"action": "update", "status": "available" if changed else "current",
                  "previous_version": current, "installed_version": current, "available_version": available,
                  "changed_files": len(changed), "revision": revision, "clients": sorted(set(clients)),
                  "state_dir": registry["state_dir"], "restart_required": False}
        if args.check:
            return result

        if changed:
            for entry in entries.values():
                candidate = {**entry, "args": [str(source / "server_entry.py")],
                             "env": {**entry["env"], "HANDOFF_STATE_DIR": str(staging / "probe-state")}}
                if probe(candidate)["version"] != available:
                    raise ValueError("新版源码未通过版本自检，已保留原安装")

        marker = ".relay-install.json"
        before[marker] = read_bytes(skill / marker)
        new_marker = encoded({"schema": 1, "files": {name: digest(data) for name, data in files.items()}})
        try:
            if changed:
                deploy(skill, source, files, old, before=before)
            checks = [probe(entry) for entry in entries.values()]
            if any(row["version"] != available for row in checks):
                raise ValueError("实际入口的版本与更新源不符")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if changed:
                # Restore just the files touched by this update. Leave unrelated data alone.
                for name in sorted(changed) + [marker]:
                    path, original = skill / name, before[name]
                    deployed = new_marker if name == marker else files.get(name)
                    if read_bytes(path) != deployed:
                        continue  # A later edit belongs to its author, not to this rollback.
                    if original is None:
                        path.unlink(missing_ok=True)
                    else:
                        write_bytes(path, original, expected=deployed)
            raise ValueError(f"更新自检失败，已保留原安装：{exc}") from exc
        result.update(status="updated" if changed else "current", installed_version=available,
                      restart_required=bool(changed), probes=checks)
        return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="共享安装 Relay 到 ~/.agents，并注册所选 MCP 客户端")
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "doctor", "uninstall", "update"):
        sub = commands.add_parser(name)
        sub.add_argument("--home", type=Path, help="显式用户根目录；可用于隔离测试，不改系统 HOME")
        sub.add_argument("--agents-dir", type=Path, help="共享根目录，默认 ~/.agents")
        if name == "update":
            sub.add_argument("--source", type=Path, help="使用指定的新源码，默认下载官方 GitHub main")
            sub.add_argument("--check", action="store_true", help="只比较版本和文件，不应用更新")
            continue
        sub.add_argument("--client", action="append", choices=CLIENTS, required=True,
                         help="可重复；generic 仅生成通用配置，不注册未知宿主")
        sub.add_argument("--config", type=Path, help="单个客户端的配置文件路径")
        if name == "install":
            sub.add_argument("--source", type=Path, default=ROOT, help="已下载的仓库目录")
            sub.add_argument("--state-dir", type=Path, help="所有已注册客户端共用的状态目录")
            sub.add_argument("--replace", action="store_true", help="允许替换冲突条目和本地改动，先备份")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 10):
        parser.error("需要 Python 3.10+")
    try:
        _, agents, _, _ = locations(args)
        metadata = agents / NAME
        metadata.mkdir(parents=True, exist_ok=True)
        with StateLock(metadata):
            result = {"install": install, "doctor": doctor, "uninstall": uninstall, "update": update}[args.action](args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"{args.action} 失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
