"""PR #12 regression tests using real source functions and synthetic credentials."""

import ast
import asyncio
import copy
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from test_config_storage import load_proxy_resolver as load_resolver


ROOT = Path(__file__).resolve().parent
ENGINE = Path(os.environ.get("PROXY_ENGINE", ROOT.parent / "automation_engine.py"))
APP = Path(os.environ.get("PROXY_APP", ROOT.parent / "app.py"))
KEY_A = "A" * 32
KEY_B = "B" * 32
ACCOUNT = {"id": "first-1", "email": "first@example.invalid"}
HTTP_PROXY = "http://user:password@proxy.example.invalid:8080"


def load_app_function(name, namespace):
    tree = ast.parse(APP.read_text(encoding="utf-8"), filename=str(APP))
    node = copy.deepcopy(next(
        node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name
    ))
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(APP), "exec"), namespace)
    return namespace[name]


def response(username="subuser_a", password="synthetic_password"):
    payload = {"items": [{"username": username, "password": password}]}
    return SimpleNamespace(read=lambda: json.dumps(payload).encode("utf-8"))


class HTTPErrorForTest(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class ProxyResolutionTests(unittest.TestCase):
    def patched(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def setUp(self):
        self.namespace = load_resolver()
        self.resolve = self.namespace["resolve_account_proxy"]
        self.parse = self.namespace["parse_proxy_string"]
        self.account = dict(ACCOUNT)
        # No test can make a real urllib request, even if an expected mock is missing.
        self.urlopen = self.patched(mock.patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP request")))
        self.build_opener = self.patched(mock.patch("urllib.request.build_opener", side_effect=AssertionError("unexpected proxy probe")))
        self.patched(mock.patch("subprocess.Popen", side_effect=AssertionError("browser launch is forbidden")))
        self.patched(mock.patch("subprocess.run", side_effect=AssertionError("process execution is forbidden")))

    def account_key(self, key=KEY_A):
        return {**self.account, "proxy": key}

    def allow_api(self, username="subuser_a"):
        self.urlopen.side_effect = None
        self.urlopen.return_value = response(username)

    def test_01_no_proxy_returns_empty_without_api(self):
        self.assertEqual(self.resolve(self.account, "US", ""), "")
        self.assertEqual(self.resolve({**self.account, "proxy": "  "}, "US", "  "), "")
        self.urlopen.assert_not_called()

    def test_02_account_proxy_overrides_global_for_supported_formats(self):
        formats = [HTTP_PROXY, "socks5://user:password@proxy.example.invalid:1080",
                   "proxy.example.invalid:8080:user:password", "user:password@proxy.example.invalid:8080",
                   "proxy.example.invalid:8080", "http://127.0.0.1:7897"]
        for proxy in formats:
            with self.subTest(proxy=proxy):
                resolved = self.resolve({**self.account, "proxy": "  " + proxy + "  "}, "US", KEY_B)
                self.assertEqual(resolved, proxy)
                self.assertIsNotNone(self.parse(resolved))
        self.urlopen.assert_not_called()

    def test_03_blank_account_uses_global_proxy(self):
        self.assertEqual(self.resolve({**self.account, "proxy": "  "}, "US", "  " + HTTP_PROXY + "  "), HTTP_PROXY)
        self.urlopen.assert_not_called()

    def test_04_plain_template_substitution_is_stable_and_account_specific(self):
        template = "http://u-{country}-{COUNTRY}-{session}-{SESSION}:p@proxy.example.invalid:8080"
        first = self.resolve(self.account, "us", template)
        repeat = self.resolve(self.account, "US", template)
        other = self.resolve({"id": "other", "email": "other@example.invalid"}, "US", template)
        self.assertEqual(first, repeat)
        self.assertNotEqual(first, other)
        self.assertIn("u-us-US-", first)
        self.assertNotIn("{", first)
        default = self.resolve(self.account, "", template)
        self.assertIn("u-tr-TR-", default)
        self.urlopen.assert_not_called()

    def test_05_global_api_key_is_cached(self):
        self.allow_api()
        first = self.resolve(self.account, "US", KEY_A)
        self.assertEqual(self.resolve(self.account, "US", KEY_A), first)
        self.assertIn("subuser_a-country-", first.replace("-type-residential", ""))
        self.assertEqual(self.urlopen.call_count, 1)

    def test_06_account_key_empty_global_is_cached(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", "")
        self.assertEqual(self.resolve(self.account_key(), "US", ""), first)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_07_account_key_ignores_unrelated_global_proxy(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", HTTP_PROXY)
        self.assertEqual(self.resolve(self.account_key(), "US", HTTP_PROXY), first)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_08_api_key_whitespace_is_normalized(self):
        self.allow_api()
        spaced = {**self.account, "proxy": " \t" + KEY_A + "\n"}
        first = self.resolve(spaced, "US", "  ")
        second = self.resolve(self.account_key(), "US", "")
        self.assertEqual(first, second)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_09_overriding_key_cannot_poison_global_key_credentials(self):
        def api(request, **kwargs):
            return response("subuser_a" if request.get_header("X-api-key") == KEY_A else "subuser_b")
        self.urlopen.side_effect = api
        first = self.resolve(self.account_key(KEY_A), "US", KEY_B)
        second = self.resolve(self.account, "US", KEY_B)
        self.assertIn("subuser_a-", first)
        self.assertIn("subuser_b-", second)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_10_same_key_accounts_share_lookup_but_keep_distinct_sessions(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", "")
        other = {"id": "second", "email": "second@example.invalid", "proxy": KEY_A}
        second = self.resolve(other, "US", "")
        self.assertNotEqual(first, second)
        self.assertIn("subuser_a-", second)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_11_cached_credentials_can_resolve_a_new_region(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", "")
        second = self.resolve(self.account_key(), "DE", "")
        self.assertIn("-country-US-", first)
        self.assertIn("-country-DE-", second)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_12_account_and_global_sources_share_same_key_lookup(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", "")
        second = self.resolve(self.account, "US", KEY_A)
        self.assertEqual(first, second)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_13_cached_account_survives_later_api_outage(self):
        self.allow_api()
        first = self.resolve(self.account_key(), "US", "")
        self.urlopen.side_effect = OSError("synthetic service outage")
        second = self.resolve(self.account_key(), "US", "")
        self.assertEqual(second, first)
        self.assertIsNotNone(self.parse(second))
        self.assertEqual(self.urlopen.call_count, 1)

    def test_14_distinct_keys_keep_distinct_credentials_and_caches(self):
        def api(request, **kwargs):
            return response("subuser_a" if request.get_header("X-api-key") == KEY_A else "subuser_b")
        self.urlopen.side_effect = api
        results = [self.resolve(self.account_key(key), "US", "") for key in (KEY_A, KEY_B, KEY_A, KEY_B)]
        self.assertEqual(results[0], results[2])
        self.assertEqual(results[1], results[3])
        self.assertNotEqual(results[0], results[1])
        self.assertEqual(self.urlopen.call_count, 2)

    def test_15_first_api_failure_is_retried_not_cached(self):
        self.urlopen.side_effect = [OSError("synthetic outage"), response()]
        with self.assertRaisesRegex(ValueError, "FloppyData"):
            self.resolve(self.account, "US", KEY_A)
        result = self.resolve(self.account, "US", KEY_A)
        self.assertIsNotNone(self.parse(result))
        self.assertEqual(self.resolve(self.account, "US", KEY_A), result)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_16_empty_api_items_are_not_cached(self):
        self.urlopen.side_effect = [SimpleNamespace(read=lambda: b'{"items": []}'), response()]
        with self.assertRaisesRegex(ValueError, "FloppyData"):
            self.resolve(self.account, "US", KEY_A)
        self.assertIsNotNone(self.parse(self.resolve(self.account, "US", KEY_A)))
        self.assertEqual(self.urlopen.call_count, 2)

    def test_17_invalid_api_json_is_not_cached(self):
        self.urlopen.side_effect = [SimpleNamespace(read=lambda: b'{not-json'), response()]
        with self.assertRaisesRegex(ValueError, "FloppyData"):
            self.resolve(self.account, "US", KEY_A)
        self.assertIsNotNone(self.parse(self.resolve(self.account, "US", KEY_A)))
        self.assertEqual(self.urlopen.call_count, 2)

    def test_18_incomplete_api_credentials_are_not_cached(self):
        self.urlopen.side_effect = [SimpleNamespace(read=lambda: b'{"items":[{"username":"only"}]}'), response()]
        with self.assertRaisesRegex(ValueError, "FloppyData"):
            self.resolve(self.account, "US", KEY_A)
        self.assertIsNotNone(self.parse(self.resolve(self.account, "US", KEY_A)))
        self.assertEqual(self.urlopen.call_count, 2)

    def test_19_api_request_uses_selected_key_and_bounded_timeout(self):
        self.allow_api()
        self.resolve(self.account_key(KEY_A), "US", KEY_B)
        args, kwargs = self.urlopen.call_args
        self.assertEqual(args[0].full_url, "https://api.floppydata.net/v2/proxy/rotating/subusers")
        self.assertEqual(args[0].get_header("X-api-key"), KEY_A)
        self.assertEqual(kwargs["timeout"], 10)

    def test_20_resolved_proxy_is_accepted_by_real_parser(self):
        self.allow_api()
        parsed = self.parse(self.resolve(self.account_key(), "US", ""))
        self.assertEqual(parsed["host"], "geo.g-w.info")
        self.assertEqual(parsed["port"], 10080)
        self.assertEqual(parsed["scheme"], "http")
        self.assertEqual(parsed["password"], "synthetic_password")
        self.assertIn("-country-US-session-", parsed["username"])

    def test_21_state_refresh_does_not_resolve_proxies(self):
        resolver_spy = mock.Mock(wraps=self.resolve)
        cfg = {"accounts": [self.account_key()], "proxy_template": KEY_A}
        namespace = {"load_config": lambda: copy.deepcopy(cfg), "time": time,
                     "get_totp": lambda secret: "000000", "ACTIVE_TASKS": {},
                     "LOGS": [], "BATCH_RUNNING": False, "resolve_account_proxy": resolver_spy}
        get_state = load_app_function("get_state", namespace)
        async def refresh():
            for _ in range(100):
                result = await get_state()
                self.assertEqual(len(result["accounts"]), 1)
        asyncio.run(refresh())
        resolver_spy.assert_not_called()
        self.urlopen.assert_not_called()

    def test_22_real_probe_handler_reuses_global_key(self):
        self.allow_api()
        proxy_handler = self.patched(mock.patch("urllib.request.ProxyHandler", wraps=__import__("urllib.request", fromlist=["ProxyHandler"]).ProxyHandler))
        opener = mock.Mock()
        opener.open.return_value = SimpleNamespace(read=lambda: json.dumps({"ip": "203.0.113.10", "country_code": "US", "country": "Test"}).encode())
        self.build_opener.side_effect = None
        self.build_opener.return_value = opener
        namespace = {"ProxyTestReq": SimpleNamespace, "load_config": lambda: {"proxy_template": KEY_A},
                     "time": time, "resolve_account_proxy": self.resolve, "json": json,
                     "asyncio": asyncio, "append_log": lambda message: None}
        handler = load_app_function("test_proxy", namespace)
        async def probe_twice():
            for _ in range(2):
                result = await handler(SimpleNamespace(target_region="US", proxy_template=""))
                self.assertTrue(result["ok"])
                self.assertEqual(result["ip"], "203.0.113.10")
        asyncio.run(probe_twice())
        self.assertEqual(self.urlopen.call_count, 1)
        self.assertEqual(opener.open.call_count, 2)
        for call in proxy_handler.call_args_list:
            self.assertIn("subuser_a-", call.args[0]["https"])

    def test_23_failed_lookup_raises_without_caching(self):
        self.urlopen.side_effect = OSError("synthetic service outage")
        with self.assertRaisesRegex(ValueError, "FloppyData"):
            self.resolve(self.account_key(), "US", "")
        self.assertEqual(self.namespace["_FLOPPY_CACHE"], {})

    def test_24_cache_is_process_local_and_not_persistent(self):
        self.allow_api()
        first = self.resolve(self.account, "US", KEY_A)
        fresh_namespace = load_resolver()
        self.assertEqual(fresh_namespace["resolve_account_proxy"](self.account, "US", KEY_A), first)
        self.assertEqual(self.urlopen.call_count, 2)

    def manual_handler(self):
        launch = mock.Mock()
        bridge_factory = mock.Mock(side_effect=lambda *args: SimpleNamespace(
            start=mock.AsyncMock(), stop=mock.AsyncMock()))
        namespace = {"AccountActionReq": SimpleNamespace, "HTTPException": HTTPErrorForTest,
                     "load_config": lambda: {"accounts": [self.account_key()], "target_region": "US", "proxy_template": ""},
                     "get_profile_dir": lambda *args: str(ROOT / "not-created-test-profile"),
                     "resolve_account_proxy": self.resolve, "parse_proxy_string": self.parse,
                     "CHROME_PATH": "not-executed-chrome.exe", "MANUAL_BRIDGES": {},
                     "LocalHttpProxyAuthBridge": bridge_factory,
                     "_launch_on_interactive_desktop": launch,
                     "append_log": lambda message: None, "time": time}
        return load_app_function("open_browser_manual", namespace), launch, bridge_factory

    def test_25_manual_browser_path_keeps_account_proxy_after_api_outage(self):
        self.allow_api()
        handler, launch, bridges = self.manual_handler()
        async def open_twice():
            request = SimpleNamespace(account_id=self.account["id"])
            self.assertTrue((await handler(request))["ok"])
            self.urlopen.side_effect = OSError("synthetic service outage")
            self.assertTrue((await handler(request))["ok"])
        asyncio.run(open_twice())
        self.assertEqual(launch.call_count, 2)
        for call in launch.call_args_list:
            self.assertTrue(any(arg.startswith("--proxy-server=http://127.0.0.1:") for arg in call.args[0]))
        self.assertEqual(bridges.call_count, 2)
        self.assertEqual(self.urlopen.call_count, 1)

    def test_26_failed_lookup_prevents_manual_browser_launch(self):
        self.urlopen.side_effect = OSError("synthetic service outage")
        handler, launch, bridges = self.manual_handler()
        with self.assertRaises(HTTPErrorForTest) as error:
            asyncio.run(handler(SimpleNamespace(account_id=self.account["id"])))
        self.assertEqual(error.exception.status_code, 502)
        self.assertIn("FloppyData", error.exception.detail)
        launch.assert_not_called()
        bridges.assert_not_called()

    def test_27_invalid_response_shapes_fail_without_caching(self):
        payloads = [None, [], {}, {"items": []}, {"items": {}}, {"items": [None]},
                    {"items": [{"username": "", "password": "p"}]},
                    {"items": [{"username": "u", "password": " "}]},
                    {"items": [{"username": 42, "password": "p"}]}]
        for payload in payloads:
            with self.subTest(payload=payload):
                self.namespace["_FLOPPY_CACHE"].clear()
                self.urlopen.side_effect = None
                self.urlopen.return_value = SimpleNamespace(read=lambda: json.dumps(payload).encode())
                with self.assertRaisesRegex(ValueError, "FloppyData"):
                    self.resolve(self.account_key(), "US", "")
                self.assertEqual(self.namespace["_FLOPPY_CACHE"], {})

    def test_28_error_message_does_not_expose_key_or_upstream_details(self):
        self.urlopen.side_effect = OSError(KEY_A + " sensitive upstream details")
        with self.assertRaises(ValueError) as error:
            self.resolve(self.account_key(), "US", "")
        self.assertNotIn(KEY_A, str(error.exception))
        self.assertNotIn("sensitive upstream details", str(error.exception))

    def test_29_failed_lookup_stops_automatic_pipeline_before_profile_or_process(self):
        tree = ast.parse(ENGINE.read_text(encoding="utf-8"))
        node = copy.deepcopy(next(node for node in ast.walk(tree)
                                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_pipeline"))
        profile = mock.Mock(side_effect=AssertionError("profile access must not happen"))
        namespace = {**self.namespace, "get_profile_dir": profile}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(ENGINE), "exec"), namespace)
        automator = SimpleNamespace(card={}, account=self.account_key(), target_region="US",
                                    proxy_template="", log=mock.Mock(), update_state=mock.Mock())
        self.urlopen.side_effect = OSError("synthetic outage")
        asyncio.run(namespace["run_pipeline"](automator, start_step=5))
        profile.assert_not_called()
        self.assertEqual(automator.update_state.call_args.kwargs["status"], "error")
        self.assertIn("FloppyData", automator.update_state.call_args.kwargs["step_message"])

    def test_30_failed_lookup_returns_probe_error_without_ip_request(self):
        namespace = {"ProxyTestReq": SimpleNamespace, "load_config": lambda: {"proxy_template": KEY_A},
                     "time": time, "resolve_account_proxy": self.resolve, "json": json,
                     "asyncio": asyncio, "append_log": mock.Mock()}
        handler = load_app_function("test_proxy", namespace)
        self.urlopen.side_effect = OSError("synthetic outage")
        result = asyncio.run(handler(SimpleNamespace(target_region="US", proxy_template="")))
        self.assertFalse(result["ok"])
        self.assertIn("FloppyData", result["message"])
        self.build_opener.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
