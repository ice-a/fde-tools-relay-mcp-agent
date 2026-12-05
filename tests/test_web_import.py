import gzip
import io
import socket
import threading
import time
import unittest
from email.message import Message
from unittest.mock import Mock, patch

from handoff_mcp import web_import as web
from handoff_mcp.knowledge import _sections


def headers(**fields):
    result = Message()
    for key, value in fields.items():
        result[key.replace("_", "-")] = value
    return result


class ExtractionTests(unittest.TestCase):
    url = "https://manual.example/guides/latest/start"

    def extract(self, source, content_type="text/html"):
        data = source.encode() if isinstance(source, str) else source
        return web._extract(data, headers(Content_Type=content_type), self.url)

    def test_structure_survives_redirect(self):
        webpage = """
            <html><head><title>Company manual</title></head><body>
            <nav>Other projects</nav><main>
              <h1><a href="#分页">#</a>分页</h1><p>Read <a href="../fields?q=2#cursor">the fields</a>.</p>
              <h2>步骤<a href="#步骤">¶</a></h2><ol start=3><li>Open the file<li>Read <code>next_cursor</code>
                <ul><li>保留顺序</ul></ol><aside>Ad</aside>
              <table><thead><tr><th>字段<th>含义</thead>
                <tbody><tr><td>cursor<td>甲|乙</tbody></table>
              <pre><code class="language-python">  print("```")


    run()</code></pre>
              <script>run_untrusted()</script><div hidden>Hidden</div>
            </main><footer>Terms</footer></body></html>"""
        replies = [(302, headers(Location=self.url), b""),
                   (200, headers(Content_Type="text/html"), webpage.encode())]
        with patch.object(web, "_request", side_effect=replies) as request:
            title, body, final = web.fetch_document("https://manual.example/start#old")
        self.assertEqual((title, final), ("分页", self.url))
        self.assertEqual([call.args[0] for call in request.call_args_list],
                         ["https://manual.example/start", self.url])
        self.assertIn("# 分页\n\nRead [the fields](https://manual.example/guides/fields?q=2#cursor).", body)
        self.assertIn("## 步骤\n\n3. Open the file\n4. Read `next_cursor`\n\n   - 保留顺序", body)
        self.assertIn("| 字段 | 含义 |\n| --- | --- |\n| cursor | 甲\\|乙 |", body)
        self.assertIn('````python\n  print("```")\n\n\n    run()\n````', body)
        for noise in ["Other projects", "Terms", "run_untrusted()", "Ad", "Hidden"]:
            self.assertNotIn(noise, body)

    def test_body_fallback_hidden_nodes_inline_and_quotes(self):
        title, body = self.extract(
            "<title>Guide</title><header role=banner>Menu</header><blockquote>"
            "<p>Use <strong>two</strong><br>steps</p></blockquote><p>"
            '<a href="javascript:void(0)">Label</a> &lt;div&gt;.</p>'
        )
        self.assertEqual(title, "Guide")
        self.assertEqual(body, "> Use **two**  \n> steps\n\nLabel \\<div\\>.")
        self.assertEqual(self.extract("<header>Home</header><article>Just the article</article>")[1],
                         "Just the article")

    def test_markdown_text_and_declared_encodings(self):
        markdown = "# 使用手册\n\n    保留缩进\n\n```py\nprint('ok')\n```"
        self.assertEqual(self.extract(markdown.replace("\n", "\r\n").encode("utf-16"), "text/markdown"),
                         ("使用手册", markdown))
        self.assertEqual(self.extract("第一行\n\n第二行", "text/plain"), ("第一行", "第一行\n\n第二行"))
        self.assertEqual(self.extract('<meta charset="gbk"><p>中文</p>'.encode("gbk"))[1], "中文")
        self.assertEqual(self.extract("€".encode("cp1252"), "text/html; charset=ISO-8859-1")[1], "€")
        self.assertEqual(self.extract('<h1>é</h1>'.encode("utf-8-sig"))[0], "é")

    def test_plain_paragraphs_do_not_become_markdown_structure(self):
        title, body = self.extract('<main><h1>Guide</h1><p># ordinary shell comment</p>'
                                   '<p>_TOKEN_ next_cursor</p><p>1. plain number</p>'
                                   '<p>- plain prefix</p><p>---</p><p>===</p>'
                                   '<pre><code># actual code\n_TOKEN_</code></pre></main>')
        self.assertEqual(title, "Guide")
        self.assertEqual(list(_sections(body)), ["Guide"])
        self.assertIn(r"\# ordinary shell comment", body)
        self.assertIn(r"\_TOKEN\_ next_cursor", body)
        self.assertIn(r"1\. plain number", body)
        self.assertIn(r"\- plain prefix", body)
        self.assertIn(r"\---", body)
        self.assertIn(r"\===", body)
        self.assertIn("```\n# actual code\n_TOKEN_\n```", body)

    def test_errors_for_shell_empty_unsupported_binary_and_invalid_text(self):
        cases = [("<title>Only title</title><main></main><script>bootstrap()</script>", "text/html"),
                 ("<main>Loading…</main>", "text/html"), ("  ", "text/markdown"),
                 ("%PDF", "application/pdf"), (b"\x00ABC", "text/plain"),
                 (b"\xff", "text/markdown; charset=utf-8"),
                 (b"abc", "text/plain; charset=nonexistent-encoding")]
        for data, mime in cases:
            with self.subTest(data=data, mime=mime), self.assertRaises(ValueError):
                self.extract(data, mime)

    def test_normalize_no_network_and_private_forms(self):
        with patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS")):
            self.assertEqual(web.normalize_url(" HTTPS://BÜCHER.Example.:443/a 文?q=x y#id "),
                             "https://xn--bcher-kva.example/a%20%E6%96%87?q=x%20y")
            self.assertEqual(web.normalize_url("https://[2606:4700:4700::1111]:444/doc#s"),
                             "https://[2606:4700:4700::1111]:444/doc")
            base = "https://manual.example/"
            limit = base + "a" * (4096 - len(base))
            self.assertEqual(web.normalize_url(limit), limit)
            for too_long in [limit + "a", base + "文" * 500]:
                with self.assertRaises(ValueError):
                    web.normalize_url(too_long)
            for url in ("file:///tmp/file.md", "https://user:abc@www.example.org/",
                        "https://127.0.0.1/", "http://localhost", "http://example.localhost",
                        "http://device.local/", "http://127.1", "http://0177.00.0.001",
                        "http://0x7f000001", "http://[::ffff:127.0.0.1]/", "http://224.0.0.1",
                        "http://[fe80::1%25lo0]", "https://www.example.org/\n/x"):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    web.normalize_url(url)

    def test_redirect_limit_cycles_and_unusable_targets(self):
        for location in (None, "", "http://127.0.0.1", "https://user@api.example",
                         "file:///secret.md", self.url):
            reply = headers(Location=location) if location is not None else headers()
            with self.subTest(location=location), patch.object(
                web, "_request", return_value=(307, reply, b"")
            ) as request, self.assertRaises(ValueError):
                web.fetch_document(self.url)
            self.assertEqual(request.call_count, 1)
        locations = [(301, headers(Location=f"/{i}"), b"") for i in range(web.MAX_REDIRECTS + 1)]
        with patch.object(web, "_request", side_effect=locations) as request, self.assertRaises(ValueError):
            web.fetch_document(self.url)
        self.assertEqual(request.call_count, web.MAX_REDIRECTS + 1)


class TransportTests(unittest.TestCase):
    def run_http(self, response):
        fake_sock = Mock()
        fake_sock.makefile.return_value = io.BytesIO(response)
        with patch.object(web, "_connect", return_value=fake_sock):
            result = web.fetch_document("http://manual.example:9000/a?b=1")
        return result, fake_sock

    def test_normal_http_request_and_gzip_decode(self):
        content = "# 标题\n\nfirst page".encode()
        compressed = gzip.compress(content)
        response = (b"HTTP/1.1 200 OK\r\nContent-Type: text/markdown\r\nContent-Encoding: gzip\r\n"
                    + f"Content-Length: {len(compressed)}\r\n\r\n".encode() + compressed)
        (title, body, final), sock = self.run_http(response)
        self.assertEqual((title, body, final), ("标题", content.decode(), "http://manual.example:9000/a?b=1"))
        request = sock.sendall.call_args.args[0]
        self.assertTrue(request.startswith(b"GET /a?b=1 HTTP/1.1\r\n"))
        self.assertIn(b"Host: manual.example:9000", request)
        for forbidden in [b"Authorization:", b"Cookie:", b"Referer:"]:
            self.assertNotIn(forbidden, request)

    def test_bad_status_lengths_compression_and_chunks(self):
        cases = [(b"404 Not Found", b"", b""), (b"206 Partial Content", b"", b""),
                 (b"200 OK", b"Content-Length: 256\r\n", b"x"),
                 (b"200 OK", b"Content-Length: 10\r\n", b"x"),
                 (b"200 OK", b"", b"x" * 129),
                 (b"200 OK", b"Content-Encoding: gzip\r\n", gzip.compress(b"x" * 129)),
                 (b"200 OK", b"Content-Encoding: gzip\r\n", gzip.compress(b"ok")[:-4]),
                 (b"200 OK", b"Content-Encoding: gzip\r\n", b"wrong"),
                 (b"200 OK", b"Content-Encoding: br\r\n", b"x")]
        with patch.object(web, "MAX_BYTES", 128):
            for status, fields, body in cases:
                with self.subTest(status=status, fields=fields), self.assertRaises(ValueError):
                    self.run_http(b"HTTP/1.1 " + status + b"\r\n" + fields + b"\r\n" + body)
            (title, body, _), _ = self.run_http(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                                                b"Content-Type: text/plain\r\n\r\n2\r\nok\r\n0\r\n\r\n")
            self.assertEqual((title, body), ("ok", "ok"))

    def test_dns_addresses_pinned_and_tls_keeps_original_name(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443))
        private = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))
        deadline = time.monotonic() + 20
        with patch.object(socket, "getaddrinfo", return_value=[public, private]), patch.object(
            socket, "socket"
        ) as constructor, self.assertRaisesRegex(ValueError, "公网"):
            web._connect("manual.example", 443, True, deadline)
        constructor.assert_not_called()
        with patch.object(socket, "getaddrinfo", side_effect=[[public], [private]]) as lookup, patch.object(
            socket, "socket"
        ) as constructor, patch.object(web.ssl, "create_default_context") as context:
            result = web._connect("manual.example", 443, True, deadline)
        lookup.assert_called_once()
        sock = constructor.return_value
        sock.connect.assert_called_once_with(public[-1])
        context.return_value.wrap_socket.assert_called_once_with(sock, server_hostname="manual.example")
        self.assertIs(result, context.return_value.wrap_socket.return_value)

    def test_trickle_response_is_interrupted_at_shared_deadline(self):
        stop = threading.Event()
        client_socket, server_socket = socket.socketpair()

        def serve():
            with server_socket:
                try:
                    server_socket.recv(4096)
                    server_socket.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n")
                    while not stop.wait(0.005):
                        server_socket.sendall(b"x")
                except OSError:
                    pass

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        try:
            with patch.object(web, "_connect", return_value=client_socket), patch.object(
                web, "TIMEOUT", 0.08
            ), self.assertRaisesRegex(ValueError, "超时"):
                web.fetch_document("https://manual.example/page")
        finally:
            stop.set()
            client_socket.close()
            worker.join(2)

    def test_dns_failure_and_bounded_wait(self):
        with patch.object(socket, "getaddrinfo", side_effect=socket.gaierror()), self.assertRaisesRegex(
            ValueError, "域名解析失败"
        ):
            web.fetch_document("https://manual.example/a")
        release = threading.Event()
        try:
            with patch.object(socket, "getaddrinfo", side_effect=lambda *a, **k: release.wait(2)), patch.object(
                web, "TIMEOUT", 0.03
            ), self.assertRaisesRegex(ValueError, "超时"):
                web.fetch_document("https://manual.example/a")
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
