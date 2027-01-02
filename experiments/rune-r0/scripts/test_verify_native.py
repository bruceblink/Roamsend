"""Regression tests for probe source identity and native marker evidence; no native claim."""
import unittest
from verify import verify_native_markers, verify_package_sources


READY = "R0_NATIVE_WINDOW_READY"
PROJECTED = "R0_NATIVE_TOKIO_PROJECTED"
QUIT = "R0_NATIVE_QUIT"
CANCEL_QUIT = "R0_NATIVE_CANCEL_QUIT"
PRE_READY = "R0_NATIVE_PRE_READY_CLOSE_REQUEST"
CLOSE = "R0_NATIVE_WINDOW_CLOSE"
SHUTDOWN = "R0_NATIVE_SHUTDOWN"
REAP_COMPLETE = "R0_NATIVE_WORKER_REAPED Complete(42)"
REAP_CANCELLED = "R0_NATIVE_WORKER_REAPED Cancelled"
REAP_FAILED = "R0_NATIVE_WORKER_REAPED Failed"

VALID = {
    "normal": [READY, PROJECTED, QUIT, SHUTDOWN, REAP_COMPLETE],
    "cancel": [READY, CANCEL_QUIT, SHUTDOWN, REAP_CANCELLED],
    "system-close": [READY, CLOSE, SHUTDOWN, REAP_CANCELLED],
    "pre-ready-close": [PRE_READY, CLOSE, SHUTDOWN, REAP_CANCELLED],
}


def log(markers):
    return "\n".join(["Metal diagnostic", *markers, "other host diagnostic"])


class NativeMarkerTests(unittest.TestCase):
    def test_all_four_valid_modes_accept_unrelated_diagnostics(self):
        for mode, markers in VALID.items():
            with self.subTest(mode=mode):
                verify_native_markers(log(markers), mode)

    def test_pre_ready_optional_ready_after_accepted_close_before_receipt(self):
        original = VALID["pre-ready-close"]
        for position in (2, 3):
            markers = original[:position] + [READY] + original[position:]
            with self.subTest(position=position):
                verify_native_markers(log(markers), "pre-ready-close")

    def test_pre_ready_early_or_after_receipt_ready_is_rejected(self):
        original = VALID["pre-ready-close"]
        for position in (0, 1, 4):
            markers = original[:position] + [READY] + original[position:]
            with self.subTest(position=position), self.assertRaises(RuntimeError):
                verify_native_markers(log(markers), "pre-ready-close")

    def test_pre_ready_duplicate_ready_is_rejected(self):
        original = VALID["pre-ready-close"]
        markers = original[:2] + [READY, READY] + original[2:]
        with self.assertRaises(RuntimeError):
            verify_native_markers(log(markers), "pre-ready-close")

    def test_missing_or_duplicate_required_markers_rejected(self):
        for mode, markers in VALID.items():
            for index, marker in enumerate(markers):
                for candidate in (markers[:index] + markers[index + 1:],
                                  markers + [marker]):
                    with self.subTest(mode=mode, marker=marker), self.assertRaises(RuntimeError):
                        verify_native_markers(log(candidate), mode)

    def test_contradictory_or_unknown_markers_rejected(self):
        for mode, markers in VALID.items():
            for extra in (READY, PROJECTED, QUIT, CANCEL_QUIT, PRE_READY,
                          CLOSE, SHUTDOWN, REAP_COMPLETE, REAP_CANCELLED,
                          REAP_FAILED, "R0_NATIVE_UNKNOWN"):
                # One extra native marker may never be accepted. The sole exception
                # is readiness inserted between close acceptance and the final receipt,
                # covered by a dedicated positive case above.
                with self.subTest(mode=mode, extra=extra), self.assertRaises(RuntimeError):
                    verify_native_markers(log(markers + [extra]), mode)

    def test_adjacent_required_marker_swaps_rejected(self):
        for mode, markers in VALID.items():
            for index in range(len(markers) - 1):
                candidate = list(markers)
                candidate[index], candidate[index + 1] = candidate[index + 1], candidate[index]
                with self.subTest(mode=mode, index=index), self.assertRaises(RuntimeError):
                    verify_native_markers(log(candidate), mode)

    def test_wrong_mode_rejected(self):
        for expected in VALID:
            for actual_mode, markers in VALID.items():
                if expected != actual_mode:
                    with self.subTest(expected=expected, actual=actual_mode), self.assertRaises(RuntimeError):
                        verify_native_markers(log(markers), expected)


class SourceIdentityTests(unittest.TestCase):
    def setUp(self):
        rune = "080b6271e3f0d3e15b2d7c0a718265217a6a8084"
        rc = "df45f402049d00b9c6baaa0b568e03cffdf6d947"
        rune_source = f"git+https://github.com/anomalyco/rune.git?rev={rune}#{rune}"
        rc_source = f"git+https://github.com/bruceblink/rune-components.git?rev={rc}#{rc}"
        self.packages = [
            {"name": name, "source": source, "version": version}
            for name, source, version in (
                ("rune", rune_source, "0.0.1"),
                ("rune-kit-core", rune_source, "0.0.1"),
                ("rune-components", rc_source, "0.1.0-rc.1"),
                ("rune-component-contracts", rc_source, "0.1.0-rc.1"),
            )
        ]

    def test_exact_rc1_graph(self):
        self.assertEqual(len(verify_package_sources(self.packages)), 4)

    def test_missing_or_duplicate_package_rejected(self):
        for index, package in enumerate(self.packages):
            with self.subTest(name=package["name"]):
                with self.assertRaises(RuntimeError):
                    verify_package_sources(self.packages[:index] + self.packages[index + 1:])
                with self.assertRaises(RuntimeError):
                    verify_package_sources(self.packages + [package])

    def test_wrong_source_or_version_rejected(self):
        for index, package in enumerate(self.packages):
            for field, value in (("source", None), ("source", "git+https://example.invalid/rune"),
                                 ("version", "0.1.0")):
                with self.subTest(name=package["name"], field=field, value=value):
                    changed = [dict(p) for p in self.packages]
                    changed[index][field] = value
                    with self.assertRaises(RuntimeError):
                        verify_package_sources(changed)

    def test_unexpected_transitive_git_source_rejected(self):
        with self.assertRaises(RuntimeError):
            verify_package_sources(self.packages + [
                {"name": "other-rune", "version": "0.0.1", "source": "git+https://example.invalid/rune"},
            ])


class SystemCloseReadinessTests(unittest.TestCase):
    def test_no_action_on_partial_ambiguous_or_closed_window(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import verify

        for output in (READY, "diagnostic: " + READY + "\n", READY + "_LATE\n",
                       READY + "\n" + CLOSE, READY + "\n" + CLOSE[:8],
                       READY + "\n" + CLOSE + "\n", READY + "\n" + READY + "\n"):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as tmp, (
                patch.object(verify, "EVIDENCE", Path(tmp))
            ), patch.object(verify, "verify_locked_sources"), patch.object(
                verify.sys, "platform", "darwin"
            ), patch.object(verify.subprocess, "Popen") as launch, patch.object(
                verify.subprocess, "run"
            ) as action:
                def stopped_child(*args, **kwargs):
                    kwargs["stdout"].write(output)
                    kwargs["stdout"].flush()
                    return launch.return_value

                action.return_value.stdout = action.return_value.stderr = ""
                launch.side_effect = stopped_child
                # A partial close marker can arrive while the child is still alive.
                if output.startswith(READY + "\n") and not output.endswith("\n"):
                    launch.return_value.poll.side_effect = [None, 0, 0]
                else:
                    launch.return_value.poll.return_value = 0
                with self.assertRaises(RuntimeError):
                    verify.native_system_close()
                action.assert_not_called()


    def test_receipt_requires_clean_exit_and_valid_log(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        import verify

        for status, markers, success in [
            (1, VALID["system-close"], False),
            (0, [READY, CLOSE, SHUTDOWN], False),
            (0, VALID["system-close"], True),
        ]:
            with self.subTest(status=status, markers=markers), tempfile.TemporaryDirectory() as tmp, (
                patch.object(verify, "EVIDENCE", Path(tmp))
            ), patch.object(verify, "verify_locked_sources"), patch.object(
                verify.sys, "platform", "darwin"
            ), patch.object(verify.subprocess, "Popen") as launch, patch.object(
                verify.subprocess, "run"
            ) as action:
                receipt = Path(tmp) / "native-system-close-action.log"
                receipt.write_text("previous run")
                child = Mock(pid=1234)
                child.poll.side_effect = [None, status]
                child.wait.return_value = status

                def start(*args, **kwargs):
                    self.assertFalse(receipt.exists())
                    output = kwargs["stdout"]
                    output.write(READY + "\n")
                    output.flush()

                    def press(command, **options):
                        self.assertEqual(command[-1], "1234")
                        output.write("\n".join(markers[1:]) + "\n")
                        output.flush()
                        return Mock(returncode=0, stdout="AX_CLOSE_PRESSED\n", stderr="")

                    action.side_effect = press
                    return child

                launch.side_effect = start
                if success:
                    verify.native_system_close()
                    self.assertEqual(receipt.read_text(), "AX_CLOSE_PRESSED\n")
                else:
                    with self.assertRaises(RuntimeError):
                        verify.native_system_close()
                    self.assertFalse(receipt.exists())
                action.assert_called_once()


if __name__ == "__main__":
    unittest.main()
