"""Local browser export ingestion, source records and offline parser regression."""

import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .evidence import MAX_FILE, file_hash, run_command


_SENSITIVE = re.compile(r"authorization|cookie|token|secret|password|passwd|api[-_]?key|session|credential|csrf|xsrf|^pwd$|^sid$", re.I)


def redact_url(value):
    parsed = urlsplit(value)
    hostname = parsed.hostname or ""
    if ":" in hostname:
        hostname = "[" + hostname + "]"
    authority = hostname + (":" + str(parsed.port) if parsed.port else "")
    query = urlencode([(k, "[REDACTED]" if _SENSITIVE.search(k) else v)
                       for k, v in parse_qsl(parsed.query, keep_blank_values=True)])
    return urlunsplit((parsed.scheme, authority, parsed.path, query, ""))


def _redact_value(value):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if _SENSITIVE.search(k) else _redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


def sanitize_har(source, include_bodies=False):
    entries = source.get("log", {}).get("entries")
    if not isinstance(entries, list) or len(entries) > 10000:
        raise ValueError("HAR 需要 log.entries 数组，最多 10000 条")
    cleaned = []
    for entry in entries:
        request, response = entry["request"], entry["response"]
        item = {"startedDateTime": entry.get("startedDateTime", ""), "time": entry.get("time", 0),
                "timings": entry.get("timings", {}), "request": {}, "response": {}}
        for original, dest in ((request, item["request"]), (response, item["response"])):
            for key in ("method", "status", "statusText", "httpVersion", "headersSize", "bodySize"):
                if key in original:
                    dest[key] = original[key]
            dest["headers"] = [{"name": h["name"], "value": "[REDACTED]" if _SENSITIVE.search(h["name"]) else
                                 redact_url(h["value"]) if h["name"].lower() in ("referer", "location") else h["value"]}
                                for h in original.get("headers", [])]
            dest["cookies"] = []
        item["request"]["url"] = redact_url(request["url"])
        item["request"]["queryString"] = [{"name": k, "value": v}
            for k, v in parse_qsl(urlsplit(item["request"]["url"]).query, keep_blank_values=True)]
        content = response.get("content", {})
        item["response"]["content"] = {"size": content.get("size", 0), "mimeType": content.get("mimeType", "")}
        item["response"]["redirectURL"] = redact_url(response.get("redirectURL", ""))
        if include_bodies:
            for body, destination in ((request.get("postData", {}), item["request"]), (content, item["response"])):
                # Retain structured JSON only. Arbitrary binary/plain bodies cannot be field-redacted.
                if "json" in body.get("mimeType", "") and body.get("text") and not body.get("encoding"):
                    try:
                        text = json.dumps(_redact_value(json.loads(body["text"])), ensure_ascii=False)
                    except (ValueError, TypeError):
                        continue
                    key = "postData" if destination is item["request"] else "content"
                    destination[key] = {"mimeType": body["mimeType"], "text": text}
        cleaned.append(item)
    return {"log": {"version": "1.2", "creator": {"name": "Relay", "version": "1"}, "entries": cleaned}}


class WebAnalysisTools:
    def __init__(self, evidence):
        self.evidence = evidence

    def import_browser_capture(self, path, include_bodies=False, session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        path = Path(path).resolve()
        if path.stat().st_size > MAX_FILE:
            raise ValueError("请求记录超过 32 MiB")
        original = path.read_bytes()
        source = json.loads(original)
        # Accept a host browser's request list as well as a native HAR export.
        if isinstance(source, list):
            source = {"log": {"entries": source}}
        cleaned = sanitize_har(source, include_bodies)
        requests = [{"method": e["request"].get("method"), "url": e["request"]["url"],
                     "status": e["response"].get("status")} for e in cleaned["log"]["entries"]]
        return self.evidence.save("browser_capture", "浏览器请求记录", {
            "source_sha256": hashlib.sha256(original).hexdigest(), "count": len(requests),
            "requests": requests, "bodies": "redacted_json" if include_bodies else "omitted"},
            {"capture.har": json.dumps(cleaned, ensure_ascii=False, indent=2)}, session_id, step_id)

    def record_javascript(self, path, source_url, locations=None, session_id=None, step_id=None):
        path = Path(path).resolve()
        if path.stat().st_size > MAX_FILE:
            raise ValueError("JavaScript 文件超过 32 MiB")
        data = path.read_bytes()
        lines = data.decode("utf-8", errors="replace").splitlines()
        records = []
        for location in locations or []:
            if not isinstance(location, dict) or set(location) - {"line", "symbol", "parameter", "notes"}:
                raise ValueError("定位记录只接受 line/symbol/parameter/notes")
            line = location.get("line")
            if type(line) is not int or not 1 <= line <= len(lines):
                raise ValueError("定位行号不在来源文件内")
            records.append({**location, "source_line": lines[line - 1]})
        return self.evidence.save("javascript", path.name, {"source_url": redact_url(source_url),
            "sha256": hashlib.sha256(data).hexdigest(), "locations": records},
            {"source.js": data}, session_id, step_id)

    def replay_parser(self, command, samples, cwd, timeout=60, session_id=None, step_id=None):
        self.evidence.validate_link(session_id, step_id)
        if not isinstance(samples, list) or not 1 <= len(samples) <= 100:
            raise ValueError("samples 必须包含 1–100 项 path/expected 记录")
        if not isinstance(command, list) or not any("{sample}" in arg for arg in command):
            raise ValueError("command 必须含 {sample} 占位符，解析器在 stdout 输出 JSON")
        cases, files = [], {}
        for index, sample in enumerate(samples):
            if not isinstance(sample, dict) or "expected" not in sample:
                raise ValueError("每个样本必须提供 path 和 expected JSON")
            path = Path(sample["path"]).resolve()
            if not path.is_file() or path.stat().st_size > MAX_FILE:
                raise ValueError("样本不存在或超过 32 MiB")
            result = run_command([arg.replace("{sample}", str(path)) for arg in command], cwd, timeout)
            stdout, stderr = result.pop("stdout"), result.pop("stderr")
            try:
                actual = json.loads(stdout)
                error = None
            except ValueError:
                actual, error = None, "解析器没有输出有效 JSON"
            passed = result["exit_code"] == 0 and not result["timed_out"] and error is None and actual == sample["expected"]
            cases.append({"sample": str(path), "sha256": file_hash(path), "expected": sample["expected"],
                          "actual": actual, "passed": passed, "error": error, **result})
            files[f"sample-{index}.bin"] = path.read_bytes()
            files[f"case-{index}.stdout.log"] = stdout
            files[f"case-{index}.stderr.log"] = stderr
        return self.evidence.save("parser_regression", "样本重放与解析回归", {
            "passed": all(case["passed"] for case in cases), "cases": cases}, files, session_id, step_id)
