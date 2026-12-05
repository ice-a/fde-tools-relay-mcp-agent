"""Fetch one public document and extract its static text using the standard library."""

from __future__ import annotations

import codecs
import http.client
import importlib.util
import ipaddress
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


MAX_BYTES = 2 * 1024 * 1024
MAX_URL_LENGTH = 4096
TIMEOUT = 15
MAX_REDIRECTS = 5
_REDIRECTS = {301, 302, 303, 307, 308}
_DNS_SLOTS = threading.BoundedSemaphore(4)
_PATH_SAFE = "/:@!$&'()*+,;=%-._~"


def _public_ip(value: str) -> str:
    ip = ipaddress.ip_address(value)
    if (not ip.is_global or ip.is_reserved or ip.is_multicast
            or isinstance(ip, ipaddress.IPv6Address)
            and (ip.is_site_local or ip.ipv4_mapped or ip.sixtofour or ip.teredo)):
        raise ValueError("链接必须使用公网地址")
    return str(ip)


def normalize_url(url: str) -> str:
    """Canonical identity for one HTTP(S) source; DNS is checked only when fetching."""
    if not isinstance(url, str) or len(url) > MAX_URL_LENGTH or re.search(r"[\x00-\x1f\x7f\\]", url):
        raise ValueError("链接包含无效字符或过长")
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("请输入带域名的 HTTP 或 HTTPS 链接")
    if parts.username is not None or parts.password is not None:
        raise ValueError("链接不能包含用户名或密码")
    host = parts.hostname
    if ":" in host or "[" in parts.netloc or "]" in parts.netloc:
        if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parts.netloc):
            raise ValueError("无效的 IPv6 地址")
        host = "[" + _public_ip(host) + "]"
    else:
        host = host.encode("idna").decode("ascii").lower().removesuffix(".")
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            labels = host.split(".")
            if (len(host) > 253 or len(labels) < 2 or labels[-1] in {"local", "localhost"}
                    or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                               for label in labels)
                    or all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", label) for label in labels)):
                raise ValueError("请输入有效的公网域名或 IP 地址")
        else:
            host = _public_ip(host)
    port = parts.port
    if port == 0:
        raise ValueError("链接端口必须大于零")
    if port is not None and port != (443 if parts.scheme == "https" else 80):
        host += f":{port}"
    normalized = urlunsplit((parts.scheme, host, quote(parts.path or "/", safe=_PATH_SAFE),
                             quote(parts.query, safe=_PATH_SAFE + "?"), ""))
    if len(normalized) > MAX_URL_LENGTH:
        raise ValueError("编码后的链接超过 4096 字符")
    return normalized


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("文档下载超时")
    return seconds


def _resolve(host: str, port: int, deadline: float) -> list:
    # getaddrinfo has no timeout. Bound both the caller's wait and outstanding lookups.
    if not _DNS_SLOTS.acquire(timeout=_remaining(deadline)):
        raise TimeoutError("域名解析超时")
    result = queue.Queue(maxsize=1)

    def lookup() -> None:
        try:
            info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            result.put(info)
        except OSError as exc:
            result.put(exc)
        finally:
            _DNS_SLOTS.release()

    threading.Thread(target=lookup, daemon=True).start()
    try:
        answers = result.get(timeout=_remaining(deadline))
    except queue.Empty as exc:
        raise TimeoutError("域名解析超时") from exc
    if isinstance(answers, OSError):
        raise ValueError("文档域名解析失败") from answers
    if not answers:
        raise ValueError("文档域名没有可用地址")
    for family, _, _, _, address in answers:
        if family not in {socket.AF_INET, socket.AF_INET6}:
            raise ValueError("链接未解析为公网 IP")
        _public_ip(address[0])
    return answers


def _connect(host: str, port: int, secure: bool, deadline: float) -> socket.socket:
    last_error = None
    # Connect the validated numeric sockaddr itself. Host is used only for TLS/HTTP.
    for family, kind, proto, _, address in _resolve(host, port, deadline):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(5.0, _remaining(deadline)))
            sock.connect(address)
            sock.settimeout(_remaining(deadline))
            if secure:
                return ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
            if isinstance(exc, ssl.SSLError):
                raise
    raise OSError("无法连接文档服务器") from last_error


def _size_error() -> ValueError:
    return ValueError("文档超过 2 MiB 大小限制")


def _read_body(response: http.client.HTTPResponse) -> bytes:
    declared = response.length
    if declared is not None and declared > MAX_BYTES:
        raise _size_error()
    body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise _size_error()
    if declared is not None and declared != len(body):
        raise ValueError("文档下载不完整")
    encoding = response.getheader("Content-Encoding", "identity").strip().lower()
    if encoding in {"gzip", "x-gzip"}:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            body = decoder.decompress(body, MAX_BYTES + 1)
        except zlib.error as exc:
            raise ValueError("文档 gzip 内容损坏") from exc
        if len(body) > MAX_BYTES or decoder.unconsumed_tail:
            raise _size_error()
        if not decoder.eof or decoder.unused_data:
            raise ValueError("文档 gzip 内容不完整或包含额外数据")
    elif encoding not in {"", "identity"}:
        raise ValueError("文档使用了不支持的 HTTP 压缩格式")
    return body


def _request(url: str, deadline: float) -> tuple[int, Message, bytes]:
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    host = parts.hostname
    port = parts.port or (443 if secure else 80)
    with closing(_connect(host, port, secure, deadline)) as sock:
        # An inactivity timeout alone can be kept alive by slowly trickling headers/body.
        expired = threading.Event()

        def interrupt() -> None:
            expired.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(_remaining(deadline), interrupt)
        timer.daemon = True
        timer.start()
        try:
            with closing(http.client.HTTPConnection(host, port)) as connection:
                connection.sock = sock
                connection.auto_open = 0
                path = parts.path + ("?" + parts.query if parts.query else "")
                headers = {"Host": parts.netloc, "Accept-Encoding": "identity",
                           "User-Agent": "Relay-MCP-Document-Importer/1", "Connection": "close"}
                connection.request("GET", path, headers=headers)
                with connection.getresponse() as response:
                    if response.status in _REDIRECTS:
                        return response.status, response.headers, b""
                    if response.status != 200:
                        raise ValueError(f"文档服务器返回 HTTP {response.status}")
                    return response.status, response.headers, _read_body(response)
        finally:
            timer.cancel()
            if expired.is_set():
                raise TimeoutError("文档下载超时")
            _remaining(deadline)


def fetch_resource(url: str, *, deadline: float | None = None) -> tuple[Message, bytes, str]:
    """Download through the same bounded, public-IP-pinned transport for every adapter."""
    current = normalize_url(url)
    visited = set()
    deadline = time.monotonic() + TIMEOUT if deadline is None else deadline
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if current in visited:
                raise ValueError("文档链接出现循环重定向")
            visited.add(current)
            status, headers, data = _request(current, deadline)
            if status not in _REDIRECTS:
                return headers, data, current
            location = headers.get("Location")
            if not location:
                raise ValueError("文档重定向缺少目标链接")
            current = normalize_url(urljoin(current, location))
    except TimeoutError as exc:
        raise ValueError("文档下载超时") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"文档连接失败 ({type(exc).__name__})") from exc
    raise ValueError("文档重定向次数超过限制")


def fetch_document(url: str, *, renderer: str = "static") -> tuple[str, str, str]:
    """Return (title, Markdown body, final canonical URL); failures raise ValueError."""
    if renderer not in {"static", "dynamic"}:
        raise ValueError("renderer 必须是 static 或 dynamic")
    headers, data, final = fetch_resource(url)
    mime = headers.get_content_type().lower()
    if mime == "application/pdf" or data.startswith(b"%PDF-"):
        title, body = extract_pdf(data, final)
    elif renderer == "dynamic" and mime in _HTML_TYPES:
        title, body = render_document(final, _decode(data, headers.get_content_charset(), True).encode("utf-8"))
    else:
        title, body = _extract(data, headers, final)
    return title, body, final


_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_TEXT_TYPES = {"text/plain", "text/markdown", "text/x-markdown"}


def import_capabilities() -> dict:
    """Report installed optional adapters without downloading or installing anything."""
    pypdf = importlib.util.find_spec("pypdf") is not None
    playwright = importlib.util.find_spec("playwright") is not None
    pdftotext = shutil.which("pdftotext")
    browser = _browser_executable() if playwright else None
    return {
        "static": {"available": True, "formats": ["html", "markdown", "text"]},
        "pdf": {"available": pypdf or pdftotext is not None, "pypdf": pypdf,
                "pdftotext": pdftotext},
        "dynamic": {"available": bool(browser and Path(browser).is_file()),
                    "playwright": playwright, "chromium": browser},
        "max_document_bytes": MAX_BYTES,
    }


def _browser_executable() -> str | None:
    """Find installed browsers without launching Playwright during environment inspection."""
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured == "0":
        package = importlib.util.find_spec("playwright")
        roots = [Path(package.origin).parent / "driver" / "package" / ".local-browsers"] if package else []
    elif configured:
        roots = [Path(configured).expanduser()]
    elif os.name == "nt":
        roots = [Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "ms-playwright"]
    elif sys.platform == "darwin":
        roots = [Path.home() / "Library" / "Caches" / "ms-playwright"]
    else:
        roots = [Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "ms-playwright"]
    patterns = ("chromium-*/chrome-win*/chrome.exe", "chromium-*/chrome-linux*/chrome",
                "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
                "chromium_headless_shell-*/chrome-win*/headless_shell.exe",
                "chromium_headless_shell-*/chrome-linux*/headless_shell")
    for root in roots:
        for pattern in patterns:
            for candidate in sorted(root.glob(pattern), reverse=True):
                if candidate.is_file():
                    return str(candidate)
    for command in ("chromium", "chromium-browser", "google-chrome", "chrome"):
        candidate = shutil.which(command)
        if candidate:
            return candidate
    if os.name == "nt":
        for environment in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            if os.environ.get(environment):
                candidate = Path(os.environ[environment]) / "Google" / "Chrome" / "Application" / "chrome.exe"
                if candidate.is_file():
                    return str(candidate)
    if sys.platform == "darwin":
        candidate = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if candidate.is_file():
            return str(candidate)
    return None


_PDF_SCRIPT = """
import json
import sys
from pypdf import PdfReader
reader = PdfReader(sys.argv[1])
if reader.is_encrypted:
    raise ValueError('Encrypted PDF is not supported')
if len(reader.pages) > 2000:
    raise ValueError('PDF has too many pages')
parts = []
size = 0
for page in reader.pages:
    text = page.extract_text() or ''
    size += len(text.encode('utf-8'))
    if size > int(sys.argv[3]):
        raise ValueError('Extracted PDF exceeds size limit')
    parts.append(text)
title = str(reader.metadata.title or '') if reader.metadata else ''
with open(sys.argv[2], 'w', encoding='utf-8') as output:
    json.dump({'title': title[:300], 'text': '\\n\\n'.join(parts)}, output, ensure_ascii=False)
"""


def extract_pdf(data: bytes, source: str) -> tuple[str, str]:
    """Extract selectable text in a bounded subprocess, using an optional local adapter."""
    if len(data) > MAX_BYTES:
        raise _size_error()
    if not data.startswith(b"%PDF-"):
        raise ValueError("PDF 文件头无效")
    use_pypdf = importlib.util.find_spec("pypdf") is not None
    executable = shutil.which("pdftotext")
    if not use_pypdf and executable is None:
        raise ValueError("PDF 提取需要安装 pypdf 或 pdftotext，可通过 import_capabilities 检查")
    with tempfile.TemporaryDirectory(prefix="relay-pdf-") as temporary:
        directory = Path(temporary)
        input_path = directory / "input.pdf"
        output_path = directory / ("output.json" if use_pypdf else "output.txt")
        input_path.write_bytes(data)
        command = ([sys.executable, "-c", _PDF_SCRIPT, str(input_path), str(output_path), str(MAX_BYTES)]
                   if use_pypdf else [executable, "-enc", "UTF-8", "-layout", str(input_path), str(output_path)])
        try:
            completed = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                       timeout=30, check=False, creationflags=_hidden_process_flags())
        except subprocess.TimeoutExpired as exc:
            raise ValueError("PDF 提取超时") from exc
        except OSError as exc:
            raise ValueError("无法启动 PDF 提取工具") from exc
        if completed.returncode != 0 or not output_path.is_file():
            raise ValueError("PDF 提取失败，请检查文件是否损坏或加密")
        if output_path.stat().st_size > MAX_BYTES * 2:
            raise _size_error()
        title = ""
        content = output_path.read_text(encoding="utf-8")
        if use_pypdf:
            import json

            result = json.loads(content)
            title, content = result["title"], result["text"]
    body = content.replace("\x0c", "\n\n").strip()
    if not body:
        raise ValueError("PDF 没有可提取文字，扫描件需要先完成 OCR")
    if len(body.encode("utf-8")) > MAX_BYTES:
        raise _size_error()
    title = title.strip() or Path(urlsplit(source).path).stem or "PDF 文档"
    # PDF text has no Markdown structure, so escape accidental block markers.
    body = _escape_block_markers(body)
    return title[:300], body


def _hidden_process_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def extract_local_document(path: Path) -> tuple[str, str]:
    """Read a user-selected local export without executing its scripts."""
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("本地文档不存在或超过 2 MiB")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _size_error()
    if path.suffix.lower() == ".pdf":
        return extract_pdf(data, path.as_uri())
    mime = "text/html" if path.suffix.lower() in {".html", ".htm"} else "text/markdown"
    headers = Message()
    headers["Content-Type"] = mime
    title, body = _extract(data, headers, path.as_uri())
    return title or path.stem, body


def render_document(url: str, data: bytes) -> tuple[str, str]:
    """Render a fresh browser page while routing HTTP through the validated transport."""
    try:
        from playwright.sync_api import Error, TimeoutError as BrowserTimeout, sync_playwright
    except ImportError as exc:
        raise ValueError("动态页面需要 Playwright 和 Chromium，请通过 import_capabilities 检查") from exc
    url = normalize_url(url)
    deadline = time.monotonic() + 30
    budget = {"requests": 0, "bytes": len(data)}
    initial = {"used": False}
    problems = []

    def handle_request(route):
        request = route.request
        if request.method != "GET" or request.resource_type in {"image", "media", "font"}:
            route.abort()
            return
        try:
            target = normalize_url(request.url)
            budget["requests"] += 1
            if budget["requests"] > 128 or budget["bytes"] > MAX_BYTES * 4:
                raise ValueError("动态页面请求数量或总大小超过限制")
            if target == url and not initial["used"]:
                initial["used"] = True
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=data)
                return
            status, headers, body = _request(target, deadline)
            budget["bytes"] += len(body)
            if budget["bytes"] > MAX_BYTES * 4:
                raise _size_error()
            allowed = {"content-type", "location", "access-control-allow-origin",
                       "access-control-allow-credentials", "content-security-policy"}
            forwarded = {name: value for name, value in headers.items() if name.lower() in allowed}
            if status in _REDIRECTS:
                normalize_url(urljoin(target, headers.get("Location", "")))
            route.fulfill(status=status, headers=forwarded, body=body)
        except (ValueError, OSError, http.client.HTTPException) as exc:
            problems.append(type(exc).__name__)
            route.abort()

    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(headless=True, executable_path=_browser_executable(), args=[
                "--disable-background-networking", "--disable-quic",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--host-resolver-rules=MAP * ~NOTFOUND",
            ])
            try:
                context = browser.new_context(service_workers="block", accept_downloads=False)
                if not hasattr(context, "route_web_socket"):
                    raise ValueError("动态页面需要支持 route_web_socket 的 Playwright 版本")
                context.route("**/*", handle_request)
                context.route_web_socket("**/*", lambda connection: connection.close())
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                try:
                    page.wait_for_load_state("networkidle", timeout=3000)
                except BrowserTimeout:
                    pass
                html = page.content().encode("utf-8")
                if len(html) > MAX_BYTES:
                    raise _size_error()
                headers = Message()
                headers["Content-Type"] = "text/html; charset=utf-8"
                return _extract(html, headers, url)
            finally:
                browser.close()
    except Error as exc:
        reason = "，部分资源被公网地址或请求限制拦截" if problems else ""
        raise ValueError(f"动态页面渲染失败，请检查 Playwright Chromium 环境{reason}") from exc


def _decode(data: bytes, charset: str | None, html: bool) -> str:
    for signature, encoding in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                                (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
                                (codecs.BOM_UTF8, "utf-8-sig")):
        if data.startswith(signature):
            charset = encoding
            break
    if not charset and html:
        meta = re.search(br"""<meta\b[^>]{0,512}?\bcharset\s*=\s*["']?\s*([\w.:-]+)""",
                         data[:8192], re.I)
        if meta:
            charset = meta.group(1).decode("ascii")
    if charset and html and charset.lower() in {"ascii", "iso-8859-1", "latin1"}:
        charset = "windows-1252"
    try:
        text = data.decode(charset or "utf-8")
    except (LookupError, UnicodeError) as exc:
        if charset or not html:
            raise ValueError("文档编码不受支持或内容损坏") from exc
        text = data.decode("windows-1252", errors="replace")
    if re.search(r"[\x00-\x08\x0e-\x1f]", text):
        raise ValueError("文档包含二进制内容")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _extract(data: bytes, headers: Message, url: str) -> tuple[str, str]:
    mime = headers.get_content_type().lower()
    if "Content-Type" not in headers and data.lstrip().startswith(b"<"):
        mime = "text/html"
    if mime == "application/octet-stream" and urlsplit(url).path.lower().endswith((".md", ".markdown", ".txt")):
        mime = "text/plain"
    if mime not in _HTML_TYPES | _TEXT_TYPES:
        raise ValueError("仅支持 HTML、Markdown 和纯文本链接")
    text = _decode(data, headers.get_content_charset(), mime in _HTML_TYPES)
    if mime in _HTML_TYPES:
        parser = _DocumentParser()
        parser.feed(text)
        parser.close()
        title, body = _render_document(parser.root, url)
    else:
        body = text.strip("\n")
        heading = re.search(r"^ {0,3}#\s+(.+)", body, re.M)
        first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
        title = heading.group(1).strip() if heading else first_line
    if not body.strip() or (mime in _HTML_TYPES and re.fullmatch(
        r"(?:loading|正在加载|加载中)\s*[.…。]*", body.strip(), re.I
    )):
        raise ValueError("未找到可提取的静态正文，可提供页面导出的 Markdown")
    if len(body.encode("utf-8")) > MAX_BYTES:
        raise _size_error()
    return (title or urlsplit(url).hostname or Path(urlsplit(url).path).stem or "文档")[:300], body


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_Node | str] = field(default_factory=list)


_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_SKIPPED = set("aside button footer form iframe nav noscript script style svg template".split())
_BLOCKS = set(("address article blockquote body caption dd details div dl dt fieldset figcaption figure "
               "h1 h2 h3 h4 h5 h6 header hgroup hr html li main ol p pre section summary table ul").split())


class _DocumentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]
        self.elements = 0

    def handle_starttag(self, tag, attrs):
        self.elements += 1
        if self.elements > 60000 or len(self.stack) > 100:
            raise ValueError("文档 HTML 结构过大或嵌套过深")
        # Browsers accept omitted end tags in lists, paragraphs and tables.
        if tag in _BLOCKS and self.stack[-1].tag == "p":
            self.stack.pop()
        if tag in {"li", "tr", "td", "th"}:
            parents = {"li": {"ul", "ol"}, "tr": {"thead", "tbody", "tfoot", "table"},
                       "td": {"tr"}, "th": {"tr"}}[tag]
            peers = {"td", "th"} if tag in {"td", "th"} else {tag}
            for i in range(len(self.stack) - 1, 0, -1):
                if self.stack[i].tag in parents:
                    break
                if self.stack[i].tag in peers:
                    del self.stack[i:]
                    break
        node = _Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _visible(node: _Node) -> bool:
    return (node.tag not in _SKIPPED and "hidden" not in node.attrs
            and node.attrs.get("role", "").lower() not in {"navigation", "contentinfo", "banner"}
            and node.attrs.get("aria-hidden", "").lower() != "true")


def _permalink(node: _Node) -> bool:
    return (node.tag == "a" and node.attrs.get("href", "").startswith("#")
            and _literal(node).strip() in {"#", "¶", "§", "🔗"})


def _walk(node: _Node):
    if _visible(node):
        yield node
        for child in node.children:
            if isinstance(child, _Node):
                yield from _walk(child)


def _literal(node: _Node | str) -> str:
    if isinstance(node, str):
        return node
    if not _visible(node):
        return ""
    if node.tag == "br":
        return "\n"
    return "".join(_literal(child) for child in node.children)


def _ticks(code: str, minimum: int) -> str:
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    return "`" * max(minimum, longest + 1)


def _escape_block_markers(text: str) -> str:
    # Ordinary HTML text can start with Markdown heading, list or underline syntax.
    text = re.sub(r"(?m)^(#{1,6}(?=\s|$)|[-+](?=\s)|[-=]+(?=[ \t]*$))", r"\\\1", text)
    return re.sub(r"(?m)^([0-9]{1,9})([.)])(?=\s)", r"\1\\\2", text)


class _Markdown:
    def __init__(self, url: str):
        self.url = url
        self.link_size = 0

    def target(self, href: str) -> str:
        if not href.strip():
            return ""
        try:
            resolved = urljoin(self.url, href)
            target = normalize_url(resolved)
            fragment = urlsplit(resolved).fragment
            if fragment:
                target += "#" + quote(fragment, safe=_PATH_SAFE + "?")
        except ValueError:
            return ""
        target = target.replace("(", "%28").replace(")", "%29")
        self.link_size += len(target)
        if self.link_size > MAX_BYTES:
            raise _size_error()
        return target

    def inline(self, node: _Node | str) -> str:
        if isinstance(node, str):
            text = re.sub(r"([\\`*~\[\]<>])", r"\\\1", re.sub(r"\s+", " ", node))
            return re.sub(r"(?<!\w)_+|_+(?!\w)", lambda match: r"\_" * len(match[0]), text)
        if not _visible(node) or node.tag in {"head", "title"} or _permalink(node):
            return ""
        tag = node.tag
        if tag == "br":
            return "  \n"
        if tag == "code":
            code = _literal(node).replace("\n", " ")
            ticks = _ticks(code, 1)
            if code.startswith(("`", " ")) or code.endswith(("`", " ")):
                code = " " + code + " "
            return ticks + code + ticks if code else ""
        if tag == "img":
            alt = self.inline(node.attrs.get("alt", "")).strip()
            target = self.target(node.attrs.get("src", "")) if alt else ""
            return f"![{alt}]({target})" if target else alt
        content = "".join(self.inline(child) for child in node.children)
        if not content.strip():
            return content
        if tag == "a":
            target = self.target(node.attrs.get("href", ""))
            return f"[{content.strip()}]({target})" if target else content
        emphasis = {"b": "**", "strong": "**", "em": "*", "i": "*", "del": "~~", "s": "~~"}.get(tag)
        if emphasis:
            return emphasis + content.strip() + emphasis
        return content

    def blocks(self, children: list) -> str:
        blocks = []
        inline = []
        for child in children:
            if isinstance(child, _Node) and not _visible(child):
                continue
            if isinstance(child, _Node) and child.tag in _BLOCKS:
                blocks.append(_escape_block_markers("".join(inline).strip()))
                inline.clear()
                blocks.append(self.block(child))
            else:
                inline.append(self.inline(child))
        blocks.append(_escape_block_markers("".join(inline).strip()))
        rendered = "\n\n".join(block for block in blocks if block)
        if len(rendered) > MAX_BYTES:
            raise _size_error()
        return rendered

    def block(self, node: _Node) -> str:
        tag = node.tag
        if tag in {"ol", "ul"}:
            return self.list_block(node)
        if tag == "table":
            return self.table(node)
        if tag == "pre":
            code = _literal(node).removeprefix("\n").removesuffix("\n")
            if not code.strip():
                return ""
            lang = ""
            for item in _walk(node):
                match = re.search(r"(?:^|\s)(?:language|lang)-([\w#+.-]+)", item.attrs.get("class", ""))
                if match:
                    lang = match.group(1)
                    break
            ticks = _ticks(code, 3)
            return f"{ticks}{lang}\n{code}\n{ticks}"
        if tag == "hr":
            return "---"
        content = self.blocks(node.children)
        if content and re.fullmatch("h[1-6]", tag):
            return "#" * int(tag[1]) + " " + " ".join(content.split())
        if content and tag == "blockquote":
            return "\n".join("> " + line if line else ">" for line in content.split("\n"))
        return content

    def list_block(self, node: _Node) -> str:
        items = []
        start = node.attrs.get("start", "1")
        number = int(start) if re.fullmatch(r"[0-9]{1,9}", start) else 1
        for item in node.children:
            if not isinstance(item, _Node) or item.tag != "li" or not _visible(item):
                continue
            value = item.attrs.get("value", "")
            if re.fullmatch(r"[0-9]{1,9}", value):
                number = int(value)
            prefix = f"{number}. " if node.tag == "ol" else "- "
            number += 1
            content = self.blocks(item.children)
            if not content:
                continue
            if len(content) + len(prefix) * (content.count("\n") + 1) > MAX_BYTES:
                raise _size_error()
            lines = content.split("\n")
            items.append(prefix + lines[0])
            indent = " " * len(prefix)
            items.extend(indent + line if line else "" for line in lines[1:])
        return "\n".join(items)

    def table(self, node: _Node) -> str:
        rows = []
        caption = ""
        for child in node.children:
            if not isinstance(child, _Node) or not _visible(child):
                continue
            if child.tag == "caption":
                caption = self.blocks(child.children)
            candidates = child.children if child.tag in {"thead", "tbody", "tfoot"} else [child]
            for row in candidates:
                if not isinstance(row, _Node) or row.tag != "tr" or not _visible(row):
                    continue
                cells = [self.blocks(cell.children).replace("\n", "<br>").replace("|", r"\|")
                         for cell in row.children
                         if isinstance(cell, _Node) and cell.tag in {"td", "th"} and _visible(cell)]
                if cells:
                    rows.append(cells)
        if not rows:
            return caption
        width = max(map(len, rows))
        if (len(rows) + 1) * width * 3 > MAX_BYTES:
            raise _size_error()
        rows.insert(1, ["---"] * width)
        lines = ["| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in rows]
        if caption:
            lines[:0] = [caption, ""]
        return "\n".join(lines)


def _render_document(root: _Node, url: str) -> tuple[str, str]:
    fallback_title = ""
    main = article = body = None
    for node in _walk(root):
        if node.tag == "title" and not fallback_title:
            fallback_title = _literal(node)
        elif main is None and (node.tag == "main" or node.attrs.get("role") == "main"):
            main = node
        elif node.tag == "article" and article is None:
            article = node
        elif node.tag == "body" and body is None:
            body = node
    chosen = main or article or body or root
    heading = ""
    h1 = next((node for node in _walk(chosen) if node.tag == "h1"), None)
    if h1:
        heading = "".join(_literal(child) for child in h1.children
                          if isinstance(child, str) or not _permalink(child))
    markdown = _Markdown(url).blocks(chosen.children)
    return " ".join((heading or fallback_title).split()), markdown
