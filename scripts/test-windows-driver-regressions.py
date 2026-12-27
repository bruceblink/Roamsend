"""Portable JSON-pipe regression tests; not Windows native acceptance evidence."""

import importlib.util
import io
import json
import queue
import tempfile
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from native_ui_windows import WindowsDriver
from native_acceptance_state import locked_sendmer_version, sendmer_version_matches, completed_receive_history_label


class WindowsResponseRegression(unittest.TestCase):
    @staticmethod
    def driver(response):
        driver = WindowsDriver.__new__(WindowsDriver)
        driver.process = Mock()
        driver.process.poll.return_value = None
        driver.process.stdin = io.StringIO()
        driver.responses = queue.Queue()
        driver.responses.put(json.dumps(response))
        return driver

    def test_success_preserves_verified_focus(self):
        value = {"id": "receive-primary", "focused": True}
        driver = self.driver({"ok": True, "value": value})
        self.assertEqual(driver.request({"op": "focus"}), value)

    def test_leave_edit_retains_actual_focus_evidence(self):
        value = {"id": "receive-primary", "focused": True, "ticket_focus_cleared": True, "tab_sent": True}
        driver = self.driver({"ok": True, "value": value})
        self.assertEqual(driver.request({"op": "leave_edit", "match": {"id": "receive-ticket"}}), value)
        self.assertEqual(json.loads(driver.process.stdin.getvalue())["op"], "leave_edit")

    def test_error_retains_source_location_without_request_payload(self):
        driver = self.driver({"ok": False, "error": "failed", "location": {
            "operation": "dialog", "line": 123, "error_id": "NativeFailure",
        }})
        with self.assertRaisesRegex(RuntimeError, r"operation=dialog, line=123, error_id=NativeFailure") as caught:
            driver.request({"op": "dialog", "path": "private-fixture-path"})
        self.assertNotIn("private-fixture-path", str(caught.exception))

    def test_legacy_error(self):
        driver = self.driver({"ok": False, "error": "failed"})
        with self.assertRaisesRegex(RuntimeError, r"^failed$"):
            driver.request({"op": "dialog"})


class PreferenceRestoreRegression(unittest.TestCase):
    def test_save_precedes_persistence_read(self):
        spec = importlib.util.spec_from_file_location("native_pages", Path(__file__).with_name("capture-native-pages.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        toggle, save, saved = {"id": "set_auto_copy"}, {"id": "save_preferences"}, {"id": "settings-save-status"}
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory)
            config = profile / "config"
            config.mkdir()
            preferences = config / "preferences.json"
            preferences.write_text('{"auto_copy_ticket": false}', encoding="utf-8")
            calls = []

            def request(operation):
                calls.append((operation["op"], operation["match"]["id"]))
                if operation["op"] == "toggle":
                    return True
                if operation["match"] == toggle:
                    return {"checked": True}
                if operation["op"] == "activate" and operation["match"] == save:
                    preferences.write_text('{"auto_copy_ticket": true}', encoding="utf-8")
                    return True
                if operation["match"] == saved:
                    return preferences.read_text(encoding="utf-8") == '{"auto_copy_ticket": true}'
                raise AssertionError(operation)

            driver = SimpleNamespace(request=request)
            module.restore_reference_preferences(driver, SimpleNamespace(pid=42), profile,
                                                 toggle, save, saved, {"auto_copy_ticket": True})
            self.assertEqual(calls, [("toggle", "set_auto_copy"), ("find", "set_auto_copy"),
                                     ("activate", "save_preferences"), ("find", "settings-save-status")])


class TicketCopyRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("native_acceptance", Path(__file__).with_name("test-desktop-native.py"))
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        spec.loader.exec_module(cls.module)

    def harness(self, *, copied=True, auto_copy=False):
        sender = object()
        harness = Mock()
        harness.sender, harness.tickets, harness.auto_copy = sender, [], auto_copy
        harness.report = {}
        state = {"text": "", "copy_reads": 0, "pressed": False}
        ticket = "test-ticket"
        harness.value.return_value = ticket

        def request(operation):
            if operation["op"] == "clipboard_write":
                state["text"] = operation["value"]
                return True
            if operation["op"] == "clipboard_observe":
                # A fake extra value proves the evidence uses an allowlist.
                sequence = 5 if state["pressed"] else 4
                return {"sequence_before": sequence, "sequence_after": sequence,
                        "owner_pid": 100 if state["pressed"] else 200,
                        "unicode_text_available": True, "unexpected_text": ticket}
            if operation["op"] == "clipboard_read":
                if state["pressed"]:
                    state["copy_reads"] += 1
                    if copied and state["copy_reads"] == 2:
                        state["text"] = ticket
                return state["text"]
            raise AssertionError(operation)

        def press(app, key, identifier, **kwargs):
            if identifier == "send-primary" and auto_copy:
                state["text"] = ticket
            elif identifier == "copy_ticket":
                state["pressed"] = True

        harness.driver.request.side_effect = request
        harness.press.side_effect = press
        harness.ui.side_effect = lambda app, op, **kwargs: press(app, '', 'copy_ticket') if op == 'click_button' else None
        return harness, state

    def test_explicit_copy_requires_fresh_marker_and_waits_for_exact_value(self):
        for automatic in (False, True):
            for platform in ("win32", "linux"):
                with self.subTest(automatic=automatic, platform=platform), patch.object(self.module.sys, "platform", platform):
                    harness, state = self.harness(auto_copy=automatic)
                    self.assertEqual(self.module.Acceptance.start_sender(harness), "test-ticket")
                    self.assertEqual(state["copy_reads"], 2)
                    calls = [call.args[2] for call in harness.press.call_args_list]
                    if platform == "win32":
                        self.assertEqual(calls, ["send-primary", "save_ticket"])
                        harness.ui.assert_called_once_with(harness.sender, "click_button", match=harness.match.return_value)
                        harness.match.assert_called_once_with(harness.sender, "sender.copyToClipboard", "copy_ticket", role="Button")
                    else:
                        self.assertEqual(calls, ["send-primary", "copy_ticket", "save_ticket"])
                        harness.ui.assert_not_called()

    def test_failed_copy_does_not_pass_or_retry(self):
        harness, state = self.harness(copied=False, auto_copy=True)
        original = self.module.wait_for

        def bounded(description, operation, timeout=30):
            return original(description, operation, timeout=min(timeout, 0.16))

        with patch.object(self.module, "wait_for", bounded), patch.object(self.module.sys, "platform", "linux"):
            with self.assertRaisesRegex(AssertionError, "explicit copy"):
                self.module.Acceptance.start_sender(harness)
        self.assertEqual([call.args[2] for call in harness.press.call_args_list],
                         ["send-primary", "copy_ticket"])
        self.assertTrue(state["text"].endswith("-explicit-copy"))
        self.assertTrue(harness.report["explicit_copy_failures"][0]["clipboard_marker_retained"])
        self.assertNotIn("test-ticket", json.dumps(harness.report))

    def test_windows_native_read_success_does_not_require_forms_match(self):
        harness, state = self.harness()
        request = harness.driver.request.side_effect

        def enriched(operation):
            value = request(operation)
            if operation["op"] == "clipboard_observe":
                value.update(native_utf8_bytes=11, forms_utf8_bytes=0,
                             native_buffer_bytes=24, readers_match=False,
                             hidden_ticket="test-ticket")
            return value

        harness.driver.request.side_effect = enriched
        with patch.object(self.module.sys, "platform", "win32"):
            self.assertEqual(self.module.Acceptance.start_sender(harness), "test-ticket")
        observation = harness.report["explicit_copy_successes"][0]
        self.assertTrue(observation["clipboard_matches"])
        self.assertEqual(observation["clipboard_after_success"]["native_utf8_bytes"], 11)
        self.assertEqual(observation["clipboard_after_success"]["forms_utf8_bytes"], 0)
        self.assertFalse(observation["clipboard_after_success"]["readers_match"])
        self.assertNotIn("test-ticket", json.dumps(harness.report))
        self.assertNotIn("hidden_ticket", json.dumps(harness.report))
        self.assertEqual(state["copy_reads"], 2)
        self.assertEqual(harness.ui.call_count, 1)

    def test_windows_open_contention_records_actual_holder_and_keeps_exact_read(self):
        harness, state = self.harness()
        request = harness.driver.request.side_effect
        injected = False

        def transient(operation):
            nonlocal injected
            if operation["op"] == "clipboard_read" and state["pressed"] and not injected:
                injected = True
                raise RuntimeError("OpenClipboard for read failed (Win32 5; open_hwnd=123; open_pid=456; sequence=8).")
            return request(operation)

        harness.driver.request.side_effect = transient
        with patch.object(self.module.sys, "platform", "win32"):
            self.assertEqual(self.module.Acceptance.start_sender(harness), "test-ticket")
        observation = harness.report["explicit_copy_successes"][0]
        self.assertEqual(observation["native_open_failures"], 1)
        self.assertEqual(observation["last_native_open_failure"], {
            "code": 5, "open_hwnd": 123, "open_pid": 456, "sequence": 8})
        self.assertTrue(observation["clipboard_matches"])
        self.assertGreaterEqual(observation["poll_elapsed_ms"], 0)
        self.assertEqual(harness.ui.call_count, 1)
        self.assertNotIn("test-ticket", json.dumps(harness.report))

    def test_windows_metadata_does_not_replace_exact_native_read(self):
        harness, _ = self.harness(copied=False)
        request = harness.driver.request.side_effect
        original = self.module.wait_for

        def enriched(operation):
            value = request(operation)
            if operation["op"] == "clipboard_observe":
                value.update(native_utf8_bytes=True, forms_utf8_bytes=2**40,
                             native_buffer_bytes=24, readers_match=True,
                             hidden_ticket="test-ticket")
            return value

        def bounded(description, operation, timeout=30):
            return original(description, operation, timeout=min(timeout, 0.16))

        harness.driver.request.side_effect = enriched
        with patch.object(self.module, "wait_for", bounded), patch.object(self.module.sys, "platform", "win32"):
            with self.assertRaisesRegex(AssertionError, "explicit copy"):
                self.module.Acceptance.start_sender(harness)
        observation = harness.report["explicit_copy_failures"][0]
        self.assertFalse(observation["clipboard_matches"])
        after = observation["clipboard_after_failure"]
        self.assertNotIn("native_utf8_bytes", after)
        self.assertNotIn("forms_utf8_bytes", after)
        self.assertTrue(after["readers_match"])
        self.assertNotIn("test-ticket", json.dumps(harness.report))
        self.assertEqual(harness.ui.call_count, 1)

    def test_windows_failed_copy_uses_one_verified_click_and_safe_observation(self):
        harness, state = self.harness(copied=False)
        original = self.module.wait_for
        def bounded(description, operation, timeout=30):
            return original(description, operation, timeout=min(timeout, 0.16))
        with patch.object(self.module, "wait_for", bounded), patch.object(self.module.sys, "platform", "win32"):
            with self.assertRaisesRegex(AssertionError, "explicit copy"):
                self.module.Acceptance.start_sender(harness)
        self.assertEqual([call.args[2] for call in harness.press.call_args_list], ["send-primary"])
        harness.ui.assert_called_once_with(harness.sender, "click_button", match=harness.match.return_value)
        observation = harness.report["explicit_copy_failures"][0]
        self.assertEqual(observation["mechanism"], "verified-pointer")
        self.assertTrue(observation["action_returned"])
        self.assertTrue(observation["clipboard_marker_retained"])
        self.assertFalse(observation["clipboard_matches"])
        self.assertEqual(observation["clipboard_before"], {
            "sequence_before": 4, "sequence_after": 4,
            "owner_pid": 200, "unicode_text_available": True})
        self.assertEqual(observation["clipboard_after_failure"], {
            "sequence_before": 5, "sequence_after": 5,
            "owner_pid": 100, "unicode_text_available": True})
        self.assertNotIn("unexpected_text", json.dumps(harness.report))
        self.assertNotIn("test-ticket", json.dumps(harness.report))


class SettingsDisclosureRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("settings_acceptance", Path(__file__).with_name("test-desktop-native.py"))
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        spec.loader.exec_module(cls.module)

    def harness(self, *, expanded=False, click_expands=True, target_reachable=True,
                unnamed_choice=False, wrong_role=False):
        harness = Mock()
        harness.report = {}
        state = {"expanded": expanded}
        app = object()
        harness.text.side_effect = lambda _app, key: "Retry limit" if key == "preferences.retry" else key

        def find(_app, key="", identifier="", *, scroll=False, include_offscreen=False, **extra):
            if identifier == "settings-more":
                return {"id": identifier, "offscreen": False, "enabled": True, "name": "private-not-evidence"}
            if identifier == "set_retry" and state["expanded"]:
                if unnamed_choice:
                    if key != "preferences.retry" or extra.get("role") != "ComboBox" or extra.get("control") != "choice":
                        return None
                    item = {"id": "", "name": "Retry limit", "role": "Text" if wrong_role else "ComboBox"}
                else:
                    item = {"id": identifier}
                return {**item, "offscreen": not scroll,
                        "bounds": {"x": 1, "y": 900, "width": 40, "height": 30, "name": "private-not-evidence"}} if include_offscreen or scroll else None
            if identifier == "upload-rate" and state["expanded"] and target_reachable:
                return {"id": identifier, "offscreen": not scroll, "name": "private-not-evidence"} if include_offscreen or scroll else None
            return None

        def ui(_app, op, **extra):
            self.assertEqual(op, "click_button")
            if click_expands:
                state["expanded"] = True

        harness.find.side_effect = find
        harness.ui.side_effect = ui
        return harness, app

    def test_collapsed_settings_use_one_verified_click_and_real_visible_lookup(self):
        h, app = self.harness()
        self.module.Acceptance.reveal_windows_settings(h, app, "set_retry", "advanced")
        h.ui.assert_called_once_with(app, "click_button", match=h.match.return_value)
        h.press.assert_not_called()
        records = h.report["windows_settings_disclosures"]
        self.assertEqual(records[0]["controls"]["set_retry"], None)
        self.assertTrue(records[-1]["controls"]["set_retry"]["offscreen"])
        self.assertTrue(any(call.kwargs.get("scroll") is True and call.kwargs["identifier"] == "set_retry"
                            for call in h.find.call_args_list))
        self.assertNotIn("private-not-evidence", json.dumps(records))

    def test_named_combobox_without_automation_id_is_reachable(self):
        h, app = self.harness(unnamed_choice=True)
        self.module.Acceptance.reveal_windows_settings(h, app, "set_retry", "advanced")
        h.ui.assert_called_once()
        self.assertTrue(h.report["windows_settings_disclosures"][-1]["controls"]["set_retry"])
        self.assertNotIn("Retry limit", json.dumps(h.report))

    def test_named_text_is_not_a_combobox(self):
        h, app = self.harness(unnamed_choice=True, wrong_role=True)
        def single_probe(description, operation, timeout):
            self.assertFalse(operation())
            raise AssertionError("bounded wait")
        with patch.object(self.module, "wait_for", single_probe):
            with self.assertRaisesRegex(AssertionError, "not reachable"):
                self.module.Acceptance.reveal_windows_settings(h, app, "set_retry", "advanced")
        h.ui.assert_called_once()

    def test_offscreen_child_proves_expansion_without_toggling(self):
        h, app = self.harness(expanded=True)
        self.module.Acceptance.reveal_windows_settings(h, app, "upload-rate", "advanced")
        h.ui.assert_not_called()
        h.press.assert_not_called()

    def test_failed_click_cannot_pass_or_be_repeated(self):
        h, app = self.harness(click_expands=False)
        def single_probe(description, operation, timeout):
            self.assertFalse(operation())
            raise AssertionError("bounded wait")
        with patch.object(self.module, "wait_for", single_probe):
            with self.assertRaisesRegex(AssertionError, "not reachable"):
                self.module.Acceptance.reveal_windows_settings(h, app, "set_retry", "advanced")
        h.ui.assert_called_once()
        h.press.assert_not_called()
        self.assertIsNone(h.report["windows_settings_disclosures"][-1]["controls"]["set_retry"])

    def test_existing_expansion_does_not_pass_an_unreachable_target(self):
        h, app = self.harness(expanded=True, target_reachable=False)
        with self.assertRaisesRegex(AssertionError, "not reachable"):
            self.module.Acceptance.reveal_windows_settings(h, app, "upload-rate", "advanced")
        h.ui.assert_not_called()


class HistoryConfirmationRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("history_acceptance", Path(__file__).with_name("test-desktop-native.py"))
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        spec.loader.exec_module(cls.module)

    def test_confirmation_requires_enabled_exact_native_controls(self):
        app = object()
        harness = Mock()
        harness.text.side_effect = lambda _app, key: key
        keep = {"id": "keep-history", "role": "Button", "name": "workspace.keepHistory",
                "enabled": True, "offscreen": False}
        clear = {"id": "clear_history", "role": "Button", "name": "history.clear",
                 "enabled": True, "offscreen": False}
        for candidate in (None, {**clear, "enabled": False}, {**clear, "offscreen": True},
                          {**clear, "id": "clear-history-confirm"}, {**clear, "role": "Text"},
                          {**clear, "name": "wrong"}):
            with self.subTest(candidate=candidate):
                harness.find.side_effect = [keep, candidate]
                self.assertFalse(self.module.Acceptance.history_confirmation_ready(harness, app))
        harness.find.side_effect = [keep, clear]
        self.assertTrue(self.module.Acceptance.history_confirmation_ready(harness, app))
        self.assertTrue(all(call.kwargs["exact_id"] is True for call in harness.find.call_args_list))
        harness.press.assert_not_called()


class HistoryNameRegression(unittest.TestCase):
    def test_full_localized_row_name_uses_completed_receiver_and_timestamp(self):
        name = "中文-long-" * 15 + ".bin"
        correct = {"path": name, "role": "receiver", "outcome": "completed", "date": "0"}
        same_name_failed = {**correct, "outcome": "failed", "date": "1"}
        same_name_sent = {**correct, "role": "sender", "date": "2"}
        self.assertEqual(completed_receive_history_label(
            [same_name_failed, same_name_sent, correct], name, "详情", "接收", "已完成"),
            f"详情: {name} · 接收 · 已完成 · 1970-01-01 00:00:00 UTC")
        for entries in ([same_name_failed, same_name_sent], [correct, correct]):
            with self.assertRaisesRegex(AssertionError, "missing or ambiguous"):
                completed_receive_history_label(entries, name, "详情", "接收", "已完成")


class DiagnosticVersionRegression(unittest.TestCase):
    def test_current_lock_version_and_exact_report_field(self):
        root = Path(__file__).resolve().parent.parent
        expected = locked_sendmer_version(root / "Cargo.lock")
        self.assertTrue(sendmer_version_matches(f"client=0.8.0 | sendmer={expected} | last_error=none", expected))

    def test_stale_version_and_unrelated_version_rejected(self):
        self.assertFalse(sendmer_version_matches("client=0.14.1 | sendmer=0.13.0", "0.14.1"))

    def test_missing_version_rejected_even_if_unrelated_text_matches(self):
        self.assertFalse(sendmer_version_matches("client=0.14.1 | last_error=sendmer=0.14.1", "0.14.1"))

    def test_duplicate_and_partial_versions_rejected(self):
        for report in ("sendmer=0.14.1 | sendmer=0.14.1", "sendmer=0.14.10", "sendmer=0.14.1-beta"):
            with self.subTest(report=report):
                self.assertFalse(sendmer_version_matches(report, "0.14.1"))

    def test_lockfile_without_unique_sendmer_version_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            lockfile = Path(directory) / "Cargo.lock"
            for text in (
                '[[package]]\nname = "other"\nversion = "1.0.0"\n',
                '[[package]]\nname = "sendmer"\nversion = "0.13.0"\n[[package]]\nname = "sendmer"\nversion = "0.14.1"\n',
            ):
                lockfile.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "exactly one resolved"):
                    locked_sendmer_version(lockfile)


if __name__ == "__main__":
    unittest.main()
