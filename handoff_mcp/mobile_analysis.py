"""APK/IPA inventory, DEX method index and installed mobile tool adapters."""

import hashlib
import json
from pathlib import Path
import plistlib
import re
import struct
import tempfile
import zipfile

from .evidence import MAX_FILE, file_hash, run_command
from .android_manifest import parse_manifest


def dex_index(data):
    if len(data) < 112 or not re.fullmatch(rb"dex\n0[0-9]{2}\x00", data[:8]):
        raise ValueError("无效的标准 DEX 文件")
    if struct.unpack_from("<I", data, 40)[0] != 0x12345678:
        raise ValueError("DEX 字节序不支持")

    def table(count_offset, width):
        count, offset = struct.unpack_from("<II", data, count_offset)
        if count > 1000000 or offset + count * width > len(data):
            raise ValueError("DEX 索引越界")
        return count, offset

    count, offset = table(56, 4)
    strings = []
    for index in range(count):
        position = struct.unpack_from("<I", data, offset + index * 4)[0]
        for _ in range(5):
            if position >= len(data):
                raise ValueError("DEX 字符串越界")
            value = data[position]
            position += 1
            if value < 128:
                break
        else:
            raise ValueError("DEX 字符串长度无效")
        end = data.find(b"\0", position)
        if end < 0:
            raise ValueError("DEX 字符串未终止")
        strings.append(data[position:end].replace(b"\xc0\x80", b"\0").decode("utf-8", errors="replace"))
    count, offset = table(64, 4)
    try:
        types = [strings[struct.unpack_from("<I", data, offset + i * 4)[0]] for i in range(count)]
        count, offset = table(72, 12)
        prototypes = []
        for index in range(count):
            _, return_type, params = struct.unpack_from("<III", data, offset + index * 12)
            parameters = []
            if params:
                if params + 4 > len(data):
                    raise ValueError("DEX 参数列表越界")
                size = struct.unpack_from("<I", data, params)[0]
                if size > 65536 or params + 4 + size * 2 > len(data):
                    raise ValueError("DEX 参数列表越界")
                parameters = [types[struct.unpack_from("<H", data, params + 4 + i * 2)[0]] for i in range(size)]
            prototypes.append("(" + "".join(parameters) + ")" + types[return_type])
        count, offset = table(88, 8)
        methods = []
        for index in range(count):
            owner, prototype, name = struct.unpack_from("<HHI", data, offset + index * 8)
            methods.append({"index": index, "signature": types[owner] + "->" + strings[name] + prototypes[prototype]})
        return {"version": data[4:7].decode(), "types": types, "methods": methods}
    except (IndexError, struct.error) as exc:
        raise ValueError("DEX 引用的索引无效") from exc


class MobileAnalysisTools:
    def __init__(self, evidence):
        self.evidence = evidence

    def inspect_mobile_sample(self, path, platform="android", build="", session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        path = Path(path).resolve()
        if platform not in ("android", "ios", "native") or not path.is_file():
            raise ValueError("需要有效样本路径及 android/ios/native 平台")
        profile = {"name": path.name, "platform": platform, "build": build,
                   "sha256": file_hash(path), "size": path.stat().st_size,
                   "members": [], "dex": [], "native_libraries": [], "limitations": []}
        files = {}
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                members = archive.infolist()
                if len(members) > 50000 or sum(m.file_size for m in members) > 1024 * 1024 * 1024:
                    raise ValueError("样本压缩包超出索引大小限制")
                for member in members:
                    name = member.filename
                    if member.is_dir():
                        continue
                    # Read selected entries only. Archive paths never become filesystem targets.
                    ios_binary = platform == "ios" and (name.endswith(".dylib") or
                        re.fullmatch(r"Payload/[^/]+\.app/[^/.]+", name) is not None)
                    selected = name.endswith((".dex", ".so", "Info.plist", ".entitlements")) or name == "AndroidManifest.xml" or ios_binary
                    if not selected:
                        continue
                    if member.file_size > MAX_FILE:
                        profile["limitations"].append(f"{name} 超过 32 MiB，未索引")
                        continue
                    data = archive.read(member)
                    record = {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    profile["members"].append(record)
                    if name.endswith(".dex"):
                        index = dex_index(data)
                        key = f"dex-{len(profile['dex'])}.json"
                        files[key] = json.dumps(index, ensure_ascii=False, indent=2)
                        profile["dex"].append({**record, "index_file": key, "method_count": len(index["methods"])})
                    elif name == "AndroidManifest.xml":
                        manifest = parse_manifest(data)
                        files["AndroidManifest.xml"] = manifest.pop("xml")
                        profile["manifest"] = manifest
                    elif name.endswith(("Info.plist", ".entitlements")):
                        key = f"plist-{len(files)}.json"
                        parsed = plistlib.loads(data)
                        files[key] = json.dumps(parsed, ensure_ascii=False, indent=2, default=str)
                        record["index_file"] = key
                    elif name.endswith(".so") or ios_binary:
                        profile["native_libraries"].append(record)
        elif path.suffix.lower() == ".dex":
            if path.stat().st_size > MAX_FILE:
                raise ValueError("DEX 超过 32 MiB")
            index = dex_index(path.read_bytes())
            files["dex.json"] = json.dumps(index, ensure_ascii=False, indent=2)
            profile["dex"] = [{"index_file": "dex.json", "method_count": len(index["methods"])}]
        else:
            with path.open("rb") as stream:
                profile["magic"] = stream.read(16).hex()
        return self.evidence.save("mobile_sample", path.name, profile, files, session_id, step_id)

    def run_mobile_tool(self, action, path=None, device=None, package=None, script=None,
                        timeout=60, session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        if action not in ("adb_devices", "adb_logcat", "jadx", "frida", "native_symbols", "ios_symbols"):
            raise ValueError("不支持的移动端工具操作")
        for value in (device, package):
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value) or value.startswith("-")):
                raise ValueError("设备或进程标识无效")
        source = Path(path).resolve() if path else None
        if action in ("jadx", "native_symbols", "ios_symbols") and (not source or not source.is_file()):
            raise ValueError("此操作需要本地样本 path")
        self.evidence.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mobile-", dir=self.evidence.directory) as directory:
            output = Path(directory) / "jadx"
            if action == "adb_devices":
                command = ["adb", "devices", "-l"]
            elif action == "adb_logcat":
                if not device:
                    raise ValueError("采集日志需要显式指定 device")
                command = ["adb", "-s", device, "logcat", "-d", "-v", "threadtime"]
            elif action == "jadx":
                command = ["jadx", "-d", str(output), str(source)]
            elif action == "frida":
                if not device or not package or not script or not Path(script).is_file():
                    raise ValueError("Frida 需要 device、package 和用户提供的本地 script")
                command = ["frida", "-D", device, "-n", package, "-l", str(Path(script).resolve()), "-q", "-t", str(timeout)]
            elif action == "native_symbols":
                command = ["readelf", "--wide", "--symbols", str(source)]
            else:
                command = ["nm", "-g", str(source)]
            result = run_command(command, timeout=timeout + 5 if action == "frida" else timeout)
            version_args = ["version"] if command[0] == "adb" else ["--version"]
            version = run_command([command[0], *version_args], timeout=10)
            result["tool_version"] = (version["stdout"] or version["stderr"])[:2000]
            result["source_sha256"] = file_hash(source) if source else None
            files = {"stdout.log": result.pop("stdout"), "stderr.log": result.pop("stderr")}
            if action == "frida":
                files["script.js"] = Path(script).read_bytes()
                result["script_sha256"] = file_hash(script)
            if output.exists():
                # Bundle full generated sources up to a published cap, with an explicit completeness flag.
                archive_path = Path(directory) / "jadx.zip"
                total = 0
                result["output_complete"] = True
                with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
                    for item in sorted(output.rglob("*")):
                        if item.is_file() and not item.is_symlink():
                            total += item.stat().st_size
                            if total > MAX_FILE:
                                result["output_complete"] = False
                                break
                            archive.write(item, item.relative_to(output).as_posix())
                files["jadx.zip"] = archive_path.read_bytes()
            return self.evidence.save("mobile_tool", action, result, files, session_id, step_id)

    def import_mobile_artifact(self, path, kind, sample_artifact, description="", session_id=None, step_id=None):
        if kind not in ("manifest", "jadx", "frida", "adb_log", "native_symbols", "ios_plist", "ios_entitlements", "ios_log"):
            raise ValueError("未知移动端产物类型")
        sample = self.evidence.read(sample_artifact)
        if sample["kind"] != "mobile_sample":
            raise ValueError("sample_artifact 必须指向样本档案")
        path = Path(path).resolve()
        if path.stat().st_size > MAX_FILE:
            raise ValueError("产物超过 32 MiB")
        return self.evidence.save("mobile_artifact", path.name, {"type": kind, "sample_artifact": sample["artifact"],
            "description": description, "sha256": file_hash(path)}, {"artifact.bin": path.read_bytes()}, session_id, step_id)

    def compare_mobile_samples(self, before, after, session_id=None, step_id=None):
        first, second = self.evidence.read(before), self.evidence.read(after)
        if first["kind"] != "mobile_sample" or second["kind"] != "mobile_sample":
            raise ValueError("比较需要两个样本档案")
        old = {m["path"]: m["sha256"] for m in first["result"]["members"]}
        new = {m["path"]: m["sha256"] for m in second["result"]["members"]}
        changes = [{"path": name, "before": old.get(name), "after": new.get(name)}
                   for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]
        def methods(record):
            result = set()
            for dex in record["result"]["dex"]:
                content = json.loads(self.evidence.read(record["artifact_id"], dex["index_file"])["content"])
                result.update(m["signature"] for m in content["methods"])
            return result
        old_methods, new_methods = methods(first), methods(second)
        old_manifest, new_manifest = first["result"].get("manifest", {}), second["result"].get("manifest", {})
        manifest_changes = [{"field": field, "before": old_manifest.get(field), "after": new_manifest.get(field)}
                            for field in sorted(old_manifest.keys() | new_manifest.keys())
                            if old_manifest.get(field) != new_manifest.get(field)]
        return self.evidence.save("mobile_comparison", "构建差异", {"before": first["artifact"], "after": second["artifact"],
            "changed_members": changes, "manifest_changes": manifest_changes, "added_methods": sorted(new_methods - old_methods),
            "removed_methods": sorted(old_methods - new_methods)}, session_id=session_id, step_id=step_id)
