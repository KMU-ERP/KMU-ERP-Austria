"""Exercise CI change baselines against actual temporary Git histories."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASELINE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "baseline.py"
ZERO_SHA = "0" * 40


class TestCIBaseline(unittest.TestCase):
	def setUp(self):
		self.directory = tempfile.TemporaryDirectory(prefix="kmu-ci-baseline-")
		self.addCleanup(self.directory.cleanup)
		self.root = Path(self.directory.name)
		self.repository = self.root / "app"
		self.repository.mkdir()
		self.git("init", "--quiet", "--initial-branch=main")
		self.git("config", "user.name", "CI baseline test")
		self.git("config", "user.email", "ci-baseline@example.invalid")
		self.initial = self.commit("initial")

	def git(self, *arguments):
		return subprocess.run(
			["git", *arguments], cwd=self.repository, check=True, capture_output=True, text=True
		).stdout.strip()

	def commit(self, value):
		(self.repository / "app.txt").write_text(value + "\n", encoding="utf-8")
		self.git("add", "app.txt")
		self.git("commit", "--quiet", "--message", value)
		return self.git("rev-parse", "HEAD")

	def add_remote(self, branch="main"):
		remote = self.root / "origin.git"
		subprocess.run(["git", "init", "--bare", "--quiet", str(remote)], check=True, capture_output=True)
		self.git("remote", "add", "origin", str(remote))
		self.git("push", "--quiet", "origin", branch)

	def new_feature_branch(self):
		self.add_remote()
		self.git("checkout", "--quiet", "-b", "feature/complete-change")
		self.commit("first feature commit")
		self.commit("second feature commit")

	def run_baseline(self, **variables):
		environment = {key: value for key, value in os.environ.items() if not key.startswith("CI_")}
		environment.update(
			CI_PIPELINE_SOURCE="push",
			CI_COMMIT_BRANCH="feature/complete-change",
			CI_DEFAULT_BRANCH="main",
			CI_COMMIT_BEFORE_SHA=ZERO_SHA,
		)
		environment.update(variables)
		return subprocess.run(
			[sys.executable, str(BASELINE_SCRIPT)],
			cwd=self.repository,
			env=environment,
			capture_output=True,
			text=True,
			check=False,
		)

	def assert_baseline(self, expected, **variables):
		result = self.run_baseline(**variables)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(result.stdout, expected + "\n" if expected else "")
		self.assertEqual(result.stderr, "")

	def assert_failure(self, message, **variables):
		result = self.run_baseline(**variables)
		self.assertNotEqual(result.returncode, 0)
		self.assertEqual(result.stdout, "")
		self.assertIn(message, result.stderr)

	def test_merge_request_uses_its_diff_base(self):
		self.commit("second")
		self.assert_baseline(
			self.initial,
			CI_PIPELINE_SOURCE="merge_request_event",
			CI_MERGE_REQUEST_DIFF_BASE_SHA=self.initial,
			CI_COMMIT_BEFORE_SHA="invalid unused push SHA",
		)

	def test_merge_request_missing_or_invalid_base_fails(self):
		for value in ("", ZERO_SHA, "HEAD", "f" * 40):
			with self.subTest(value=value):
				self.assert_failure(
					"CI_MERGE_REQUEST_DIFF_BASE_SHA",
					CI_PIPELINE_SOURCE="merge_request_event",
					CI_MERGE_REQUEST_DIFF_BASE_SHA=value,
				)

	def test_existing_branch_push_uses_before_sha_for_all_new_commits(self):
		self.commit("first pushed commit")
		self.commit("second pushed commit")
		self.assert_baseline(self.initial, CI_COMMIT_BEFORE_SHA=self.initial)

	def test_invalid_nonzero_push_base_fails(self):
		for value in ("HEAD~1", "f" * 40, "not-a-commit", "000"):
			with self.subTest(value=value):
				self.assert_failure("CI_COMMIT_BEFORE_SHA", CI_COMMIT_BEFORE_SHA=value)

	def test_blob_sha_is_rejected_as_a_push_baseline(self):
		blob = self.git("hash-object", "app.txt")
		self.assert_failure("CI_COMMIT_BEFORE_SHA", CI_COMMIT_BEFORE_SHA=blob)

	def test_first_feature_push_uses_default_merge_base_including_every_commit(self):
		self.new_feature_branch()
		self.assertNotEqual(self.initial, self.git("rev-parse", "HEAD~1"))
		self.assert_baseline(self.initial)
		self.assert_baseline(self.initial, CI_COMMIT_BEFORE_SHA="")

	def test_missing_default_tracking_ref_is_fetched(self):
		self.new_feature_branch()
		self.git("update-ref", "-d", "refs/remotes/origin/main")
		self.assert_baseline(self.initial)
		self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), self.initial)

	def test_diverged_default_branch_uses_common_ancestor_instead_of_default_tip(self):
		self.new_feature_branch()
		self.git("checkout", "--quiet", "main")
		default_tip = self.commit("new default branch commit")
		self.git("push", "--quiet", "origin", "main")
		self.git("checkout", "--quiet", "feature/complete-change")
		self.assertNotEqual(default_tip, self.initial)
		self.assert_baseline(self.initial)

	def test_nested_default_branch_name_is_supported(self):
		self.git("branch", "-m", "release/main")
		self.add_remote("release/main")
		self.git("checkout", "--quiet", "-b", "feature/complete-change")
		self.commit("feature")
		self.assert_baseline(self.initial, CI_DEFAULT_BRANCH="release/main")

	def test_first_default_branch_push_scans_everything_without_a_remote(self):
		self.assert_baseline(None, CI_COMMIT_BRANCH="main")

	def test_tag_scans_everything(self):
		self.assert_baseline(None, CI_COMMIT_TAG="v1.0.0", CI_COMMIT_BEFORE_SHA="invalid unused SHA")

	def test_schedules_and_other_pipeline_sources_scan_everything(self):
		for source in ("schedule", "web", "api", "parent_pipeline", ""):
			with self.subTest(source=source):
				self.assert_baseline(
					None, CI_PIPELINE_SOURCE=source, CI_COMMIT_BEFORE_SHA="invalid unused SHA"
				)

	def test_first_feature_push_missing_default_branch_fails(self):
		self.assert_failure("CI_DEFAULT_BRANCH", CI_DEFAULT_BRANCH="")

	def test_invalid_default_branch_cannot_be_used_as_a_git_argument(self):
		self.assert_failure("valid Git branch name", CI_DEFAULT_BRANCH="../invalid")

	def test_first_feature_push_fetch_failure_is_reported(self):
		self.assert_failure("Unable to fetch", CI_DEFAULT_BRANCH="main")

	def test_orphan_branch_scans_everything(self):
		self.add_remote()
		self.git("checkout", "--quiet", "--orphan", "orphan")
		self.commit("unrelated root")
		self.assert_baseline(None, CI_COMMIT_BRANCH="orphan")


if __name__ == "__main__":
	unittest.main()
