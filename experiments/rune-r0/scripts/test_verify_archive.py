"""Exercise the integrity validator, including optimized Python runs."""
import json
from pathlib import Path
import tempfile
import unittest
import warnings
import zipfile

from test_verify_native import VALID, log
from verify_archive import LOCALES, SOURCE_FILES, STATES, digest, verify_archive

COMMIT = "1" * 40
TREE = "2" * 40
SOURCES = {name: digest(name.encode()) for name in SOURCE_FILES}


def fixture_files():
    files = {
        "environment.txt": ("\n".join([COMMIT, TREE, "sha1",
            *(f"{sha}  {name}" for name, sha in SOURCES.items())]) + "\n").encode(),
    }

    def pair(name):
        png = (name + "/image").encode()
        tree = (name + "/tree").encode()
        files[name + ".png"] = png
        files[name + ".json"] = tree
        return {"png_sha256": digest(png), "tree_sha256": digest(tree)}

    receipt = {name: pair(name) for name in ("initial", "toggled")}
    receipt["progress_cycles"] = {
        locale: [
            {**pair(f"progress-{locale}-{state}"), "locale": locale, "state": state}
            for state in STATES
        ] for locale in LOCALES
    }
    files["headless-result.json"] = json.dumps(receipt).encode()
    return files


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "evidence.zip"
        self.files = fixture_files()

    def write_archive(self, duplicate=False):
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in self.files.items():
                archive.writestr(name, data)
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr("initial.json", b"duplicate")
        return digest(self.path.read_bytes())

    def verify(self, duplicate=False):
        sha = self.write_archive(duplicate)
        return verify_archive(self.path, sha, COMMIT, TREE, SOURCES)

    def lifecycle_files(self):
        names = (
            "tests::headless_accepted_quit_invalidates_projection_and_waits_for_cleanup",
            "tests::headless_quit_before_first_frame_joins_pending_worker",
            "worker::tests::completion_before_close_is_reaped_but_late_ui_result_discarded",
            "worker::tests::repeated_quit_does_not_extend_budget_and_timeout_retains_handle",
        )
        self.files["test.log"] = ("running 4 tests\n" +
            "".join(f"test {name} ... ok\n" for name in names) +
            "test result: ok. 4 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 1s\n"
        ).encode()
        for mode in ("normal", "cancel", "pre-ready-close"):
            name = "native" if mode == "normal" else f"native-{mode}"
            self.files[name + ".log"] = log(VALID[mode]).encode()

    def replay(self):
        return verify_archive(self.path, self.write_archive(), COMMIT, TREE, SOURCES,
                              lifecycle=True)

    def test_lifecycle_requires_all_three_modes(self):
        self.lifecycle_files()
        self.assertEqual(self.replay()["lifecycle"]["rust_passed"], 4)
        del self.files["native-cancel.log"]
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            self.replay()

    def test_swapped_cancel_log(self):
        self.lifecycle_files()
        self.files["native-cancel.log"] = self.files["native.log"]
        with self.assertRaisesRegex(RuntimeError, "cancel: invalid native"):
            self.replay()

    def test_incomplete_or_inconsistent_rust_results(self):
        self.lifecycle_files()
        original = self.files["test.log"]
        for before, after in [(b"headless_quit", b"different_test"),
                              (b"4 passed", b"5 passed"), (b"0 failed", b"1 failed"),
                              (b"running 4", b"running 3"), (b" ... ok", b" ... FAILED")]:
            self.files["test.log"] = original.replace(before, after)
            with self.subTest(before=before), self.assertRaises(ValueError):
                self.replay()

    def test_lifecycle_rejects_incomplete_or_corrupt_elapsed_time(self):
        self.lifecycle_files()
        original = self.files["test.log"]
        for elapsed in (b"", b"0.", b"NaNs", b"-1s", b"1s trailing"):
            self.files["test.log"] = original.replace(b"finished in 1s", b"finished in " + elapsed)
            with self.subTest(elapsed=elapsed), self.assertRaisesRegex(ValueError, "Rust test summary"):
                self.replay()

    def test_complete_receipt(self):
        self.assertEqual(self.verify()["headless_pairs"], 14)

    def test_wrong_archive_digest(self):
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "archive SHA-256"):
            verify_archive(self.path, "0" * 64, COMMIT, TREE, SOURCES)

    def test_wrong_checkout(self):
        self.files["environment.txt"] = self.files["environment.txt"].replace(
            COMMIT.encode(), b"3" * 40)
        with self.assertRaisesRegex(ValueError, "checkout identity"):
            self.verify()

    def test_wrong_source_hash(self):
        self.files["environment.txt"] = self.files["environment.txt"].replace(
            SOURCES["Cargo.lock"].encode(), b"3" * 64)
        with self.assertRaisesRegex(ValueError, "source file hash mismatch: Cargo.lock"):
            self.verify()

    def test_missing_snapshot(self):
        del self.files["progress-zh-Hans-verified.png"]
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            self.verify()

    def test_swapped_tree(self):
        self.files["toggled.json"] = self.files["initial.json"]
        with self.assertRaisesRegex(ValueError, "evidence hash mismatch: toggled.json"):
            self.verify()

    def test_missing_progress_state(self):
        receipt = json.loads(self.files["headless-result.json"])
        receipt["progress_cycles"]["en"].pop()
        self.files["headless-result.json"] = json.dumps(receipt).encode()
        with self.assertRaisesRegex(ValueError, "incomplete progress cycle"):
            self.verify()

    def test_wrong_locale_or_state_identity(self):
        receipt = json.loads(self.files["headless-result.json"])
        receipt["progress_cycles"]["en"][1]["state"] = "measured_partial"
        self.files["headless-result.json"] = json.dumps(receipt).encode()
        with self.assertRaisesRegex(ValueError, "progress identity/order mismatch"):
            self.verify()

    def test_duplicate_archive_entry(self):
        with self.assertRaisesRegex(ValueError, "duplicate entries"):
            self.verify(duplicate=True)


if __name__ == "__main__":
    unittest.main()
