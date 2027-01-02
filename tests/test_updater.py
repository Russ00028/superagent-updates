import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock

import updater


class UpdaterTestBase(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="updater-test-")
        self.updates_dir = os.path.join(self.base, "updates")
        os.makedirs(self.updates_dir, exist_ok=True)
        self.patchers = [
            unittest.mock.patch.object(updater, "_base_path", side_effect=lambda: self.base),
            unittest.mock.patch.object(updater, "_updates_dir", side_effect=self._updates_dir),
            unittest.mock.patch.dict(os.environ, {"SUPERAGENT_NO_RESTART": "1"}),
        ]
        for p in self.patchers:
            p.start()
        self._reset()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        shutil.rmtree(self.base, ignore_errors=True)

    def _updates_dir(self):
        os.makedirs(self.updates_dir, exist_ok=True)
        return self.updates_dir

    def _reset(self):
        with updater._job_lock:
            updater._jobs.clear()
            updater._latest_job = {}
            updater._active_job_id = ""
            updater._job_seq = 0
        updater._restart_pending = False
        updater._last_error = ""
        updater._pending_full = False
        updater._last_check = {}
        updater._last_apply = {}

    def _write_json(self, rel, data):
        path = os.path.join(self.base, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path

    def _wait_job(self, job_id, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = updater.get_update_job(job_id)
            if job and job.get("state") in ("done", "error"):
                return job
            time.sleep(0.02)
        return updater.get_update_job(job_id)

    def _manifest(self, version="2.0.0", full_required=False):
        return {
            "version": version,
            "released": "2026-12-29",
            "notes": "test",
            "full_required": full_required,
            "code": {"url": "https://example.test/code.zip", "sha256": "a"},
            "full": {"url": "https://example.test/full.zip", "sha256": "b"},
        }

    def _staging_with(self, files):
        staging = tempfile.mkdtemp(prefix="staging-test-")
        self.addCleanup(shutil.rmtree, staging, True)
        for rel, content in files.items():
            path = os.path.join(staging, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        return staging


class CodeUpdateTests(UpdaterTestBase):
    def test_zero_diff_is_success_and_syncs_version_only(self):
        with open(os.path.join(self.base, "a.py"), "w", encoding="utf-8") as f:
            f.write("same")
        staging = self._staging_with({"a.py": "same"})
        applied = updater.apply_code_update(staging)
        self.assertEqual(applied, [])
        self.assertTrue(updater._last_apply.get("already_current"))
        updater.record_installed_version(self._manifest("2.0.0"))
        local = updater.get_local_version()
        self.assertEqual(local["version"], "2.0.0")
        self.assertNotIn("full_version", local)

    def test_code_update_copies_changed_file_and_records_version(self):
        with open(os.path.join(self.base, "a.py"), "w", encoding="utf-8") as f:
            f.write("old")
        staging = self._staging_with({"a.py": "new"})
        applied = updater.apply_code_update(staging)
        self.assertEqual(applied, ["a.py"])
        with open(os.path.join(self.base, "a.py"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "new")
        self.assertFalse(updater._last_apply.get("already_current"))

    def test_record_installed_version_preserves_full_version(self):
        self._write_json("version.json", {"version": "1.0.0", "full_version": "1.0.0"})
        updater.record_installed_version(self._manifest("2.0.0"))
        local = updater.get_local_version()
        self.assertEqual(local["version"], "2.0.0")
        self.assertEqual(local["full_version"], "1.0.0")
        updater.record_installed_version(self._manifest("2.0.0"), full_applied=True)
        self.assertEqual(updater.get_local_version()["full_version"], "2.0.0")


class CheckTests(UpdaterTestBase):
    def test_full_required_detected_after_code_already_at_remote_version(self):
        self._write_json("version.json", {"version": "2.0.0"})
        manifest = self._manifest("2.0.0", full_required=True)
        with unittest.mock.patch.object(updater, "_fetch_json", return_value=manifest):
            result = updater.check_for_update()
        self.assertTrue(result["success"])
        self.assertTrue(result["version_update_available"] is False)
        self.assertTrue(result["full_pending"])
        self.assertTrue(result["update_available"])
        self.assertEqual(result["recommended_kind"], "full")

        updater.record_installed_version(manifest, full_applied=True)
        with unittest.mock.patch.object(updater, "_fetch_json", return_value=manifest):
            result2 = updater.check_for_update()
        self.assertFalse(result2["full_pending"])
        self.assertFalse(result2["update_available"])
        self.assertEqual(result2["recommended_kind"], "")

    def test_manifest_sizes_and_full_required_published(self):
        self._write_json("version.json", {"version": "1.0.0"})
        manifest = self._manifest("2.0.0", full_required=False)
        manifest["code"]["size"] = 1234
        manifest["full"]["size"] = 5678
        with unittest.mock.patch.object(updater, "_fetch_json", return_value=manifest):
            result = updater.check_for_update()
        self.assertEqual(result["code_size"], 1234)
        self.assertEqual(result["full_size"], 5678)
        self.assertEqual(result["recommended_kind"], "code")


class JobTests(UpdaterTestBase):
    def _checked(self, **overrides):
        base = {
            "success": True,
            "update_available": True,
            "version_update_available": True,
            "full_required": False,
            "full_pending": False,
            "recommended_kind": "code",
            "local_version": "1.0.0",
            "remote_version": "2.0.0",
            "manifest": self._manifest("2.0.0"),
            "code_available": True,
            "full_available": True,
            "code_size": 10,
            "full_size": 20,
            "error": "",
        }
        base.update(overrides)
        return base

    def test_auto_code_zero_diff_finishes_without_restart(self):
        with open(os.path.join(self.base, "a.py"), "w", encoding="utf-8") as f:
            f.write("same")
        staging = self._staging_with({"a.py": "same"})
        download = {"kind": "code", "staging": staging, "size": 4, "sha256": "x"}
        with unittest.mock.patch.object(updater, "check_for_update", return_value=self._checked()), \
                unittest.mock.patch.object(updater, "download_update", return_value=download), \
                unittest.mock.patch.object(updater, "_schedule_restart", return_value={"scheduled": False, "mode": "dev"}):
            res = updater.start_update_job("auto")
            self.assertTrue(res["success"])
            job = self._wait_job(res["job_id"])
        self.assertEqual(job["state"], "done")
        self.assertTrue(job["already_current"])
        self.assertEqual(job["effective_kind"], "code")
        self.assertEqual(updater.get_local_version()["version"], "2.0.0")

    def test_auto_full_required_chooses_full(self):
        download = {"kind": "full", "staging": self.base, "size": 4, "sha256": "x"}
        checked = self._checked(full_required=True, full_pending=True, recommended_kind="full")
        calls = []

        def fake_download(kind, manifest=None, log_fn=None, progress_cb=None):
            calls.append(kind)
            return download

        def fake_apply_full(staging, log_fn=None):
            return os.path.join(self.base, "_apply_update.bat")

        with unittest.mock.patch.object(updater, "check_for_update", return_value=checked), \
                unittest.mock.patch.object(updater, "download_update", side_effect=fake_download), \
                unittest.mock.patch.object(updater, "apply_full_update", side_effect=fake_apply_full), \
                unittest.mock.patch.object(updater, "_schedule_restart", return_value={"scheduled": False, "mode": "dev"}):
            res = updater.start_update_job("auto")
            job = self._wait_job(res["job_id"])
        self.assertEqual(calls, ["full"])
        self.assertEqual(job["effective_kind"], "full")
        self.assertEqual(job["state"], "done")
        self.assertEqual(updater.get_local_version().get("full_version"), "2.0.0")

    def test_auto_no_update_is_already_current(self):
        checked = self._checked(update_available=False, version_update_available=False, recommended_kind="")
        with unittest.mock.patch.object(updater, "check_for_update", return_value=checked), \
                unittest.mock.patch.object(updater, "download_update") as dl:
            res = updater.start_update_job("auto")
            job = self._wait_job(res["job_id"])
        self.assertTrue(job["already_current"])
        self.assertEqual(job["state"], "done")
        dl.assert_not_called()

    def test_code_failure_falls_back_to_full_in_auto(self):
        staging = self._staging_with({"a.py": "same"})
        code_download = {"kind": "code", "staging": staging, "size": 4, "sha256": "x"}
        full_download = {"kind": "full", "staging": self.base, "size": 4, "sha256": "x"}
        calls = []

        def fake_download(kind, manifest=None, log_fn=None, progress_cb=None):
            calls.append(kind)
            return code_download if kind == "code" else full_download

        with unittest.mock.patch.object(updater, "check_for_update", return_value=self._checked()), \
                unittest.mock.patch.object(updater, "download_update", side_effect=fake_download), \
                unittest.mock.patch.object(updater, "apply_code_update", side_effect=RuntimeError("boom")), \
                unittest.mock.patch.object(updater, "apply_full_update", return_value="bat"), \
                unittest.mock.patch.object(updater, "_schedule_restart", return_value={"scheduled": False, "mode": "dev"}):
            res = updater.start_update_job("auto")
            job = self._wait_job(res["job_id"])
        self.assertEqual(calls, ["code", "full"])
        self.assertEqual(job["effective_kind"], "full")
        self.assertIn("boom", job["fallback_reason"])
        self.assertEqual(job["state"], "done")

    def test_second_job_is_rejected_while_active(self):
        gate = threading.Event()
        checked = self._checked()

        def slow_check(log_fn=None):
            gate.wait(0.5)
            return checked

        with unittest.mock.patch.object(updater, "check_for_update", side_effect=slow_check), \
                unittest.mock.patch.object(updater, "download_update", side_effect=RuntimeError("stop")):
            first = updater.start_update_job("auto")
            second = updater.start_update_job("auto")
            gate.set()
            self._wait_job(first["job_id"])
        self.assertTrue(first["success"])
        self.assertFalse(second["success"])
        self.assertTrue(second.get("busy"))

    def test_status_exposes_capabilities_and_job(self):
        status = updater.get_status()
        self.assertTrue(status["capabilities"]["async"])
        self.assertTrue(status["capabilities"]["progress"])
        self.assertTrue(status["capabilities"]["restart"])
        self.assertIn("job", status)


if __name__ == "__main__":
    unittest.main()
