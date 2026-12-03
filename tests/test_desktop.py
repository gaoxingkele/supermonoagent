import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from supermonoagent import desktop


class DesktopTest(unittest.TestCase):
    def test_frozen_host_reenters_dispatcher(self):
        with patch.object(desktop.sys, "frozen", True, create=True), patch.object(desktop.sys, "executable", "C:/app/SuperMonoAgent.exe"):
            self.assertEqual(desktop.host_command("127.0.0.1", 9123), ["C:/app/SuperMonoAgent.exe", "host", "--host", "127.0.0.1", "--port", "9123"])

    def test_source_host_uses_daemon_module(self):
        with patch.object(desktop.sys, "frozen", False, create=True):
            self.assertEqual(desktop.host_command("127.0.0.1", 9123)[1:3], ["-m", "supermonoagent"])

    def test_workspace_and_legacy_urls(self):
        url = desktop.page_url("https://relay.example/", renderer="webgl", token="a&b")
        self.assertEqual(urlsplit(url).path, "/workspace")
        self.assertEqual(parse_qs(urlsplit(url).query), {"renderer": ["webgl"], "shell": ["desktop"]})
        self.assertEqual(parse_qs(urlsplit(url).fragment), {"token": ["a&b"]})
        self.assertEqual(urlsplit(desktop.page_url("http://localhost:6769", legacy=True)).path, "/")

    def test_remote_query_preserved_and_unsafe_urls_rejected(self):
        self.assertEqual(parse_qs(urlsplit(desktop.page_url("https://relay.example/workspace?code=abc")).query)["code"], ["abc"])
        for url in ["file:///tmp/x", "javascript:alert(1)", "https://a:b@host", "http://host\\@other", "http://host:99999", "http://host\n/"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                desktop.page_url(url)

    def test_remote_does_not_start_local_host_or_fetch_local_token(self):
        with patch.object(desktop, "start_host") as start, patch.object(desktop, "health") as health:
            args = desktop.argument_parser().parse_args(["--url", "https://relay.example", "--renderer", "dom"])
            self.assertEqual(urlsplit(desktop.connection_url(args)).netloc, "relay.example")
            start.assert_not_called()
            health.assert_not_called()

    def test_browser_workspace_option_keeps_the_shared_workspace_ui(self):
        args = desktop.argument_parser().parse_args(["--url", "https://relay.example", "--workspace"])
        self.assertEqual(urlsplit(desktop.connection_url(args, browser=True)).path, "/workspace")
        self.assertEqual(urlsplit(desktop.page_url("https://relay.example", browser=True)).path, "/")

    def test_local_token_file_bootstrap_without_http_token_exposure(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as directory:
            (Path(directory) / "token").write_text("file-token", encoding="utf-8")
            args = desktop.argument_parser().parse_args(["--state-dir", directory, "--port", "9912"])
            with patch.object(desktop, "port_open", return_value=True), patch.object(desktop, "health", return_value={"ok": True, "role": "daemon"}):
                url = desktop.connection_url(args)
            self.assertNotIn("token", parse_qs(urlsplit(url).query))
            self.assertEqual(parse_qs(urlsplit(url).fragment), {"token": ["file-token"]})

    def test_secondary_manifest_enabled_for_native_local_desktop_only(self):
        from pathlib import Path
        import os
        origin = "http://127.0.0.1:6769/workspace"
        manifest = "C:/owned-private-fixture/workspaces.json"
        with patch.dict(os.environ, {"SUPERMONO_DESKTOP_LOCAL_WORKSPACES_FILE": manifest}), patch.object(
            desktop, "connection_url", return_value=origin
        ), patch("supermonoagent.frontend.local_page_url", return_value=origin) as frontend, patch("builtins.print"):
            desktop.main(["--print-url"])
            self.assertEqual(frontend.call_args.kwargs["local_workspaces_file"], Path(manifest))
            frontend.reset_mock()
            desktop.main(["--print-url"], browser=True)
            self.assertNotIn("local_workspaces_file", frontend.call_args.kwargs)
            frontend.reset_mock()
            desktop.main(["--print-url", "--url", "https://relay.example"])
            frontend.assert_not_called()

    def test_webview_explicitly_uses_edgechromium(self):
        from types import SimpleNamespace
        import sys
        from unittest.mock import Mock
        webview = SimpleNamespace(create_window=Mock(), start=Mock())
        with patch.dict(sys.modules, {"webview": webview}), patch.object(desktop, "connection_url", return_value="http://localhost:6769/workspace"), patch("supermonoagent.frontend.local_page_url", return_value="http://127.0.0.1:6771/workspace") as frontend, patch("supermonoagent.desktop_assistant.DesktopAssistant") as assistant, patch("supermonoagent.desktop_files.DesktopFiles"), patch.object(desktop, "NativeUpdateRecovery") as recovery, patch.object(desktop.sys, "platform", "win32"):
            desktop.main(['--state-dir', 'C:/owned-preferences-fixture'])
        from pathlib import Path
        icon = Path(desktop.__file__).parent / "static" / "app-icon.ico"
        self.assertTrue(icon.is_file())
        self.assertEqual(assistant.call_args.kwargs['preferences_path'], Path('C:/owned-preferences-fixture/assistant-preferences.json'))
        frontend.assert_called_once_with("http://localhost:6769/workspace", owner_token_file=Path('C:/owned-preferences-fixture/token'))
        webview.start.assert_called_once_with(webview.create_window.return_value.show, gui="edgechromium", icon=str(icon))
        url = webview.create_window.call_args.args[1]
        self.assertEqual(urlsplit(url)._replace(query="").geturl(), "http://127.0.0.1:6771/workspace")
        self.assertEqual(len(parse_qs(urlsplit(url).query)["native_window"][0]), 32)
        recovery.assert_called_once_with(webview.create_window.return_value, url)

    def test_hidden_smoke_waits_for_native_bridge_responses(self):
        from unittest.mock import Mock

        window = Mock()
        window.run_js.side_effect = [False, "true"]
        desktop._drain_smoke_bridge(window)
        self.assertEqual(window.run_js.call_count, 2)
        self.assertIn("_returnValuesCallbacks", window.run_js.call_args.args[0])

    def test_cockpit_profile_uses_existing_loopback_and_configures_the_native_bridge(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import os
        from pathlib import Path
        from unittest.mock import Mock

        profile = Mock(collector_port=57764, collector_state=Path('collector'),
                       workspace_routes_file=Path('routes.json'), ui_update_dir=Path('ui-profile'))
        with patch.dict(os.environ), redirect_stdout(StringIO()), patch(
            "supermonoagent.desktop_cockpit.load_profile", return_value=profile,
        ) as load, patch.object(desktop, "connection_url", return_value="http://127.0.0.1:6769/workspace"), patch(
            "supermonoagent.frontend.local_page_url", return_value="http://127.0.0.1:6771/workspace",
        ) as frontend:
            desktop.main(["--cockpit-profile", "profile.json", "--no-start", "--print-url"])
            self.assertEqual(os.environ["SUPERMONO_COCKPIT_LOCAL_STATE"], str(Path('collector')))
            self.assertEqual(os.environ["SUPERMONO_COCKPIT_PORT"], "57764")
        load.assert_called_once_with(Path("profile.json"), primary_port=6769)
        profile.start.assert_called_once_with(start_missing=False)
        self.assertEqual(frontend.call_args.kwargs["update_root"], str(Path('ui-profile')))
        self.assertEqual(frontend.call_args.kwargs["local_workspaces_file"], Path('routes.json'))

    def test_cockpit_background_starts_only_profile_services(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from pathlib import Path
        from unittest.mock import Mock

        for flags, start_missing in (([], True), (["--no-start"], False)):
            with self.subTest(flags=flags):
                profile = Mock()
                output = StringIO()
                with redirect_stdout(output), patch("supermonoagent.desktop_cockpit.load_profile", return_value=profile) as load, patch.object(
                    desktop, "connection_url"
                ) as connect, patch.object(desktop, "start_host") as primary, patch(
                    "supermonoagent.frontend.local_page_url"
                ) as frontend, patch.object(desktop.webbrowser, "open") as browser, patch.dict(
                    desktop.sys.modules, {"webview": None}
                ):
                    desktop.main(["--cockpit-background", "--cockpit-profile", "private.json", "--port", "9912", *flags])
                load.assert_called_once_with(Path("private.json"), primary_port=9912)
                profile.start.assert_called_once_with(start_missing=start_missing)
                connect.assert_not_called()
                primary.assert_not_called()
                frontend.assert_not_called()
                browser.assert_not_called()
                self.assertEqual(output.getvalue(), "")

    def test_cockpit_background_rejects_missing_profile_and_non_background_combinations(self):
        from contextlib import redirect_stderr
        from io import StringIO

        profile = ["--cockpit-profile", "private.json"]
        for flags, browser in (
            ([], False),
            (profile, True),
            (profile + ["--url", "https://relay.example"], False),
            (profile + ["--url", ""], False),
            (profile + ["--legacy"], False),
            (profile + ["--host", "::1"], False),
            (profile + ["--host", "localhost"], False),
            (profile + ["--print-url"], False),
            (profile + ["--smoke-test"], False),
        ):
            with self.subTest(flags=flags, browser=browser), redirect_stderr(StringIO()), patch(
                "supermonoagent.desktop_cockpit.load_profile"
            ) as load, patch.object(desktop, "connection_url") as connect:
                with self.assertRaises(SystemExit) as failure:
                    desktop.main(["--cockpit-background", *flags], browser=browser)
                self.assertEqual(failure.exception.code, 2)
                load.assert_not_called()
                connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
