"""Audit the resolved Bench environment without hiding scanner failures."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


class AuditError(Exception):
	"""The dependency scan did not produce a usable audit."""


def _resolve_purelib(python: str) -> Path:
	try:
		result = subprocess.run(
			[python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
			check=True,
			capture_output=True,
			text=True,
		)
	except (OSError, subprocess.CalledProcessError) as exc:
		raise AuditError("could not resolve the Bench Python package directory") from exc

	purelib = Path(result.stdout.strip())
	if not purelib.is_absolute() or not purelib.is_dir():
		raise AuditError("Bench Python returned a missing or invalid package directory")
	return purelib


def _read_report(output: Path) -> dict[str, Any]:
	try:
		report = json.loads(output.read_text(encoding="utf-8"))
	except (OSError, UnicodeError, json.JSONDecodeError) as exc:
		raise AuditError("the scanner did not produce a readable JSON report") from exc

	if not isinstance(report, dict) or report.get("bomFormat") != "CycloneDX":
		raise AuditError("the scanner report is not CycloneDX")
	if not isinstance(report.get("specVersion"), str) or not report["specVersion"]:
		raise AuditError("the CycloneDX report is missing its specification version")
	if type(report.get("version")) is not int or report["version"] < 1:
		raise AuditError("the CycloneDX report has an invalid document version")

	components = report.get("components")
	if not isinstance(components, list) or not components:
		raise AuditError("the CycloneDX report contains no scanned components")
	if any(
		not isinstance(component, dict)
		or not isinstance(component.get("name"), str)
		or not component["name"]
		or not isinstance(component.get("type"), str)
		or not component["type"]
		for component in components
	):
		raise AuditError("the CycloneDX report contains invalid components")

	vulnerabilities = report.get("vulnerabilities", [])
	if not isinstance(vulnerabilities, list) or any(
		not isinstance(vulnerability, dict)
		or not isinstance(vulnerability.get("id"), str)
		or not vulnerability["id"]
		for vulnerability in vulnerabilities
	):
		raise AuditError("the CycloneDX report contains invalid vulnerabilities")
	return report


def audit_dependencies(python: str, output: Path) -> int:
	"""Report upstream advisories, but fail if collection or scanning fails."""
	try:
		output.parent.mkdir(parents=True, exist_ok=True)
		# An earlier job or failed invocation must never supply this scan's report.
		output.unlink(missing_ok=True)
		purelib = _resolve_purelib(python)
		result = subprocess.run(
			[
				"pip-audit",
				"--path",
				str(purelib),
				"--skip-editable",
				"--progress-spinner=off",
				"--format",
				"cyclonedx-json",
				"--output",
				str(output),
			],
			check=False,
		)
		# Both advisories and fatal scanner errors can return 1. Only a complete
		# report with actual advisories makes that status informational.
		if result.returncode not in (0, 1):
			raise AuditError(f"the scanner exited with status {result.returncode}")
		report = _read_report(output)
		vulnerabilities = report.get("vulnerabilities", [])
		if result.returncode == 1 and not vulnerabilities:
			raise AuditError("the scanner failed without reported vulnerability findings")
	except (AuditError, OSError) as exc:
		print(f"Dependency audit failed: {exc}", file=sys.stderr)
		return 1

	if vulnerabilities:
		print(
			f"Dependency advisories were found ({len(vulnerabilities)} vulnerability records); "
			f"inspect {output}. Upstream advisories are informational."
		)
	else:
		print(f"Dependency audit completed without known vulnerabilities; report: {output}.")
	return 0


def main(argv: list[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"--python", required=True, help="Python executable from the resolved Bench environment"
	)
	parser.add_argument("--output", required=True, type=Path, help="Destination CycloneDX JSON report")
	args = parser.parse_args(argv)
	return audit_dependencies(args.python, args.output)


if __name__ == "__main__":
	raise SystemExit(main())
