"""Optional UI regression. Run with Playwright plus Chromium or installed Chrome."""
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_mcp.adapters import MockAdapter
from handoff_mcp.dashboard import create_dashboard
from handoff_mcp.engine import HandoffEngine


def wait_for(page, expression):
    # Evaluate directly through the browser driver; keep the real page's CSP enabled.
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if page.evaluate(expression):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"Browser condition did not become true: {expression}")


class BoardBrowserTests(unittest.TestCase):
    def test_polling_keeps_nodes_focus_and_scroll_while_updates_arrive(self):
        with tempfile.TemporaryDirectory() as temporary, sync_playwright() as playwright:
            engine = HandoffEngine(MockAdapter(), temporary)
            steps = [{"id": f"s{i}", "goal": f"Review task {i}", "input":{"goal":"Review"}} for i in range(12)]
            sid = engine.start_session("Browser regression", steps, execution_mode="parallel")["session_id"]
            claimed = engine.claim_next_step(sid, "test-agent", model="test-model")["step"]
            owner = {"agent_id":"test-agent", "claim_token":claimed["claim_token"]}
            server = create_dashboard(engine, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # Prefer Playwright's installed browser, fall back to the local Chrome channel.
                channel = None if Path(playwright.chromium.executable_path).is_file() else "chrome"
                browser = playwright.chromium.launch(channel=channel)
                page = browser.new_page(viewport={"width":1440, "height":720})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{server.server_port}")
                page.wait_for_selector(".step.is-active")
                page.locator("#search").fill("review")
                page.evaluate("""() => {
                    const byId = id => document.getElementById(id);
                    window.cards = [...document.querySelectorAll('.step')];
                    window.gauge = cards[0].querySelector('progress');
                    window.option = byId('session').selectedOptions[0];
                    window.side = byId('sessions').firstChild;
                    window.activity = byId('activity').firstChild;
                    side.focus({preventScroll:true});
                    window.scrollTo(0, 500);
                    window.savedY = window.scrollY;
                    window.syncs = 0;
                    new MutationObserver(() => ++window.syncs).observe(byId('updated'), {childList:true});
                    window.queueWrites = 0;
                    new MutationObserver(list => window.queueWrites += list.length)
                        .observe(byId('steps'), {childList:true,subtree:true,attributes:true});
                }""")
                wait_for(page, "window.syncs >= 2")
                self.assertEqual(page.evaluate("window.queueWrites"), 0, "unchanged polls wrote to the task queue")
                stable = """() => cards.every((node,i) => node === document.querySelectorAll('.step')[i])
                    && gauge === cards[0].querySelector('progress') && side === document.activeElement
                    && option === document.getElementById('session').selectedOptions[0]
                    && savedY > 0 && savedY === window.scrollY && document.getElementById('search').value === 'review'"""
                self.assertTrue(page.evaluate(stable))
                engine.update_step_progress(sid, "s0", **owner, progress_percent=67, message="Updated on the board")
                wait_for(page, "gauge.value === 67 && cards[0].querySelector('.step-message').textContent === 'Updated on the board'")
                self.assertTrue(page.evaluate(stable))
                self.assertTrue(page.evaluate("activity.isConnected"))
                page.route("**/api/board", lambda route: route.abort())
                wait_for(page, "document.getElementById('connection').textContent === '连接中断'")
                self.assertTrue(page.evaluate("cards.every(node => node.isConnected)"))
                page.unroute("**/api/board")
                wait_for(page, "document.getElementById('alert').hidden")
                page.locator("[data-filter=active]").click()
                self.assertEqual(page.locator(".step").count(), 1)
                # Simulate time passing without touching the server snapshot.
                page.evaluate("Date.now = () => 9999999999999")
                page.wait_for_selector("#empty-filter", state="visible")
                page.locator("[data-filter=pending]").click()
                self.assertEqual(page.locator(".step.is-stale .badge").inner_text(), "租约到期")
                self.assertEqual(page.locator("#search").input_value(), "review")
                other = engine.start_session("Another session", steps[:1], execution_mode="parallel")["session_id"]
                page.locator(f'#session option[value="{other}"]').wait_for(state="attached")
                page.locator("#session").select_option(other)
                page.locator("#session").select_option(sid)
                page.reload()
                page.wait_for_selector(".step.is-active")
                self.assertEqual(page.locator("#session").input_value(), sid)
                self.assertFalse(errors, errors)
                browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
