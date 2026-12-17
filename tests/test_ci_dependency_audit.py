"""Checks for CI audit failures that must not look like upstream advisories."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.ci.audit_dependencies import audit_dependencies, main


class TestDependencyAudit(unittest.TestCase):
	def setUp(self):
		self.temporary = tempfile.TemporaryDirectory()
		self.addCleanup(self.temporary.cleanup)
		self.directory = Path(self.temporary.name)
		self.purelib = self.directory / "site-packages"
		self.purelib.mkdir()
		self.output = self.directory / "reports" / "dependencies.cdx.json"
		self.python = "/bench/env/bin/python"

	def _report(self, *, vulnerabilities=False):
		report = {
			"bomFormat": "CycloneDX",
			"specVersion": "1.4",
			"version": 1,
			"components": [{"type": "library", "name": "example", "version": "1.0"}],
		}
		if vulnerabilities:
			report["vulnerabilities"] = [{"id": "GHSA-test-example"}]
		return report

	def _scan(self, returncode, report):
		def run(command, **kwargs):
			if command[0] == self.python:
				return subprocess.CompletedProcess(command, 0, stdout=f"{self.purelib}\n", stderr="")
			self.assertEqual(command[0], "pip-audit")
			self.assertFalse(self.output.exists(), "the previous report must be removed before scanning")
			if report is not None:
				self.output.write_text(
					report if isinstance(report, str) else json.dumps(report), encoding="utf-8"
				)
			return subprocess.CompletedProcess(command, returncode)

		stdout, stderr = io.StringIO(), io.StringIO()
		with (
			patch("scripts.ci.audit_dependencies.subprocess.run", side_effect=run) as run_mock,
			contextlib.redirect_stdout(stdout),
			contextlib.redirect_stderr(stderr),
		):
			status = audit_dependencies(self.python, self.output)
		return status, stdout.getvalue(), stderr.getvalue(), run_mock

	def test_success_audits_the_resolved_environment_and_keeps_scanner_output(self):
		status, stdout, stderr, run_mock = self._scan(0, self._report())
		self.assertEqual(status, 0)
		self.assertIn("without known vulnerabilities", stdout)
		self.assertFalse(stderr)
		self.assertEqual(run_mock.call_count, 2)
		resolve_command = run_mock.call_args_list[0].args[0]
		self.assertEqual(resolve_command[:3], [self.python, "-I", "-c"])
		self.assertIn("sysconfig.get_path('purelib')", resolve_command[3])
		self.assertEqual(
			run_mock.call_args_list[1].args[0],
			[
				"pip-audit",
				"--path",
				str(self.purelib),
				"--skip-editable",
				"--progress-spinner=off",
				"--format",
				"cyclonedx-json",
				"--output",
				str(self.output),
			],
		)
		self.assertEqual(run_mock.call_args_list[1].kwargs, {"check": False})

	def test_findings_are_informational_only_with_a_valid_report(self):
		status, stdout, stderr, _ = self._scan(1, self._report(vulnerabilities=True))
		self.assertEqual(status, 0)
		self.assertIn("1 vulnerability records", stdout)
		self.assertIn("informational", stdout)
		self.assertFalse(stderr)

	def test_exit_one_without_findings_is_a_failure(self):
		status, _, stderr, _ = self._scan(1, self._report())
		self.assertEqual(status, 1)
		self.assertIn("failed without reported vulnerability findings", stderr)

	def test_unexpected_scanner_exit_with_a_report_still_fails(self):
		for returncode in (2, -9):
			with self.subTest(returncode=returncode):
				status, _, stderr, _ = self._scan(returncode, self._report(vulnerabilities=True))
				self.assertEqual(status, 1)
				self.assertIn(f"status {returncode}", stderr)

	def test_missing_report_is_a_failure_for_clean_and_advisory_statuses(self):
		for returncode in (0, 1):
			with self.subTest(returncode=returncode):
				status, _, stderr, _ = self._scan(returncode, None)
				self.assertEqual(status, 1)
				self.assertIn("readable JSON report", stderr)

	def test_stale_report_cannot_turn_a_failed_scan_into_success(self):
		self.output.parent.mkdir()
		self.output.write_text(json.dumps(self._report(vulnerabilities=True)), encoding="utf-8")
		status, _, _, _ = self._scan(1, None)
		self.assertEqual(status, 1)
		self.assertFalse(self.output.exists())

	def test_invalid_json_and_non_cyclonedx_reports_fail(self):
		for report in ("not json", [], {"bomFormat": "unrelated"}):
			with self.subTest(report=report):
				status, _, _, _ = self._scan(0, report)
				self.assertEqual(status, 1)

	def test_missing_document_versions_fail(self):
		for field in ("specVersion", "version"):
			with self.subTest(field=field):
				report = self._report()
				del report[field]
				status, _, _, _ = self._scan(0, report)
				self.assertEqual(status, 1)

	def test_empty_or_malformed_components_fail(self):
		for components in ([], None, [None], [{"type": "library"}]):
			with self.subTest(components=components):
				report = self._report(vulnerabilities=True)
				report["components"] = components
				status, _, _, _ = self._scan(1, report)
				self.assertEqual(status, 1)

	def test_malformed_vulnerabilities_cannot_justify_exit_one(self):
		for vulnerabilities in (None, "found", [None], [{}]):
			with self.subTest(vulnerabilities=vulnerabilities):
				report = self._report()
				report["vulnerabilities"] = vulnerabilities
				status, _, _, _ = self._scan(1, report)
				self.assertEqual(status, 1)

	def test_scanner_could_not_start_is_a_failure(self):
		with (
			patch(
				"scripts.ci.audit_dependencies.subprocess.run",
				side_effect=[
					subprocess.CompletedProcess([], 0, stdout=f"{self.purelib}\n", stderr=""),
					FileNotFoundError("pip-audit executable not found"),
				],
			),
			contextlib.redirect_stderr(io.StringIO()) as stderr,
		):
			self.assertEqual(audit_dependencies(self.python, self.output), 1)
		self.assertIn("pip-audit executable not found", stderr.getvalue())

	def test_python_resolution_failure_prevents_scanning_and_removes_old_report(self):
		self.output.parent.mkdir()
		self.output.write_text(json.dumps(self._report()), encoding="utf-8")
		with (
			patch(
				"scripts.ci.audit_dependencies.subprocess.run",
				side_effect=subprocess.CalledProcessError(1, [self.python]),
			) as run_mock,
			contextlib.redirect_stderr(io.StringIO()),
		):
			self.assertEqual(audit_dependencies(self.python, self.output), 1)
		self.assertEqual(run_mock.call_count, 1)
		self.assertFalse(self.output.exists())

	def test_missing_or_relative_package_directory_prevents_scanning(self):
		for directory in ("", "relative/site-packages", str(self.directory / "missing")):
			with (
				self.subTest(directory=directory),
				patch(
					"scripts.ci.audit_dependencies.subprocess.run",
					return_value=subprocess.CompletedProcess([], 0, stdout=directory, stderr=""),
				) as run_mock,
				contextlib.redirect_stderr(io.StringIO()),
			):
				self.assertEqual(audit_dependencies(self.python, self.output), 1)
				self.assertEqual(run_mock.call_count, 1)

	def test_cli_passes_the_python_and_output_arguments(self):
		with patch("scripts.ci.audit_dependencies.audit_dependencies", return_value=1) as audit_mock:
			self.assertEqual(main(["--python", self.python, "--output", str(self.output)]), 1)
		audit_mock.assert_called_once_with(self.python, self.output)


if __name__ == "__main__":
	unittest.main()
