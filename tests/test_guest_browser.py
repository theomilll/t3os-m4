import contextlib
import importlib.machinery
import importlib.util
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

path = Path(__file__).resolve().parents[1] / "guest/lib/t3os/guest_browser.py"
loader = importlib.machinery.SourceFileLoader("browser", str(path))
browser = importlib.util.module_from_spec(importlib.util.spec_from_loader("browser", loader))
loader.exec_module(browser)


class BrowserTests(unittest.TestCase):
    def test_m4_defaults_to_webkit_and_checks_the_requested_chrome_package(self):
        with mock.patch.object(browser, "M4", True), mock.patch.dict(browser.os.environ, T3OS_BROWSER="auto"), \
                mock.patch.object(browser.os, "access", return_value=True), \
                mock.patch.object(browser.os.path, "isfile", return_value=False), \
                mock.patch.object(browser.Path, "resolve", return_value=Path(browser.CHROME)), \
                mock.patch.object(browser.os, "stat", return_value=SimpleNamespace(st_uid=0)), \
                mock.patch.object(browser.subprocess, "run") as query:
            self.assertEqual(browser.engine(), "WebKit")
            query.assert_not_called()
            browser.os.environ["T3OS_BROWSER"] = "chrome"
            query.return_value = SimpleNamespace(returncode=0, stdout=b"installed amd64")
            with self.assertRaisesRegex(ValueError, "ARM64"):
                browser.engine()
            query.side_effect = [SimpleNamespace(returncode=0, stdout=data)
                                 for data in (b"installed arm64", b"/opt/google/chrome/chrome\n")]
            self.assertEqual(browser.engine(), "Chrome")

    def test_blank_and_self_test_have_no_url(self):
        self.assertEqual(vars(browser.arguments([])), {"url": None, "self_test": False})
        self.assertEqual(vars(browser.arguments(["--self-test"])), {"url": None, "self_test": True})

    def test_browser_selection_does_not_silently_replace_requested_chrome(self):
        with mock.patch.dict(browser.os.environ, T3OS_BROWSER="auto"), \
                mock.patch.object(browser.os, "access", return_value=False):
            self.assertEqual(browser.engine(), "WebKit")
            browser.os.environ["T3OS_BROWSER"] = "chrome"
            with self.assertRaisesRegex(ValueError, "dev/guest chrome"):
                browser.engine()

    def test_installed_chrome_and_webkit_choice(self):
        with mock.patch.dict(browser.os.environ, T3OS_BROWSER="auto"), \
                mock.patch.object(browser.os, "access", return_value=True), \
                mock.patch.object(browser.os.path, "isfile", return_value=True):
            self.assertEqual(browser.engine(), "Chrome")
            browser.os.environ["T3OS_BROWSER"] = "webkit"
            self.assertEqual(browser.engine(), "WebKit")
            browser.os.environ["T3OS_BROWSER"] = "unknown"
            with self.assertRaises(ValueError):
                browser.engine()

    def test_preserves_web_addresses(self):
        for url in ("http://localhost:8080", "http://[::1]:3000/", "HTTPS://example.org/a%20b?q=x#title"):
            with self.subTest(url=url):
                self.assertEqual(browser.arguments([url]).url, url)

    def test_rejects_non_web_and_malformed_addresses(self):
        for url in ("", "file:///tmp/page", "javascript:alert(1)", "data:text/html,page", "about:blank",
                    "/tmp/page", "//example.org", "https:///path", "https://[::1", "https://host:99999",
                    "https://bad host", "http://host\n", "https://\\example.org"):
            with self.subTest(url=url):
                self.assert_invalid([url])

    def test_no_external_page_in_self_test(self):
        self.assert_invalid(["--self-test", "https://example.org"])
        self.assert_invalid(["https://example.org", "--self-test"])
        self.assert_invalid(["--self"])

    def assert_invalid(self, args):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            browser.arguments(args)
        self.assertEqual(error.exception.code, 2)


class NavigationTests(unittest.TestCase):
    policy = SimpleNamespace(NAVIGATION_ACTION=0, NEW_WINDOW_ACTION=1, RESPONSE=2)

    def navigate(self, kind, url, gesture=True):
        view, decision = mock.Mock(), mock.Mock()
        action = decision.get_navigation_action.return_value
        action.get_request.return_value.get_uri.return_value = url
        action.is_user_gesture.return_value = gesture
        repository = SimpleNamespace(WebKit=SimpleNamespace(PolicyDecisionType=self.policy))
        with mock.patch.dict(sys.modules, {"gi.repository": repository}):
            handled = browser.decide_policy(view, decision, kind)
        self.assertEqual(handled, decision.ignore.called)
        return handled, view

    def test_file_and_external_protocols_are_blocked(self):
        for kind in (self.policy.NAVIGATION_ACTION, self.policy.NEW_WINDOW_ACTION):
            for url in ("file:///tmp/page", "mailto:user@example.org", "javascript:alert(1)"):
                with self.subTest(kind=kind, url=url):
                    handled, view = self.navigate(kind, url)
                    self.assertTrue(handled)
                    view.load_uri.assert_not_called()

    def test_normal_web_navigation_uses_webkit(self):
        handled, view = self.navigate(self.policy.NAVIGATION_ACTION, "https://example.org")
        self.assertFalse(handled)
        view.load_uri.assert_not_called()

    def test_only_clicked_links_open_in_place_of_a_popup(self):
        url = "https://example.org"
        for gesture in (False, True):
            handled, view = self.navigate(self.policy.NEW_WINDOW_ACTION, url, gesture)
            self.assertTrue(handled)
            self.assertEqual(view.load_uri.call_args_list, [mock.call(url)] if gesture else [])


if __name__ == "__main__":
    unittest.main()
