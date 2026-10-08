"""Choose a complete GitLab change baseline for linting and security scans."""

import os
import re
import subprocess
import sys
from collections.abc import Mapping

SHA_PATTERN = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
NULL_SHAS = {"", "0" * 40, "0" * 64}


class BaselineError(RuntimeError):
	"""The requested diff cannot be established safely."""


def _git(*arguments: str) -> subprocess.CompletedProcess:
	try:
		return subprocess.run(["git", *arguments], capture_output=True, text=True, check=False)
	except OSError as exc:
		raise BaselineError("Git is unavailable.") from exc


def _commit(reference: str) -> str | None:
	result = _git("rev-parse", "--verify", f"{reference}^{{commit}}")
	if result.returncode:
		return None
	value = result.stdout.strip()
	if not SHA_PATTERN.fullmatch(value):
		raise BaselineError("Git returned an invalid commit identifier.")
	return value


def _required_commit(value: str, variable: str) -> str:
	if value in NULL_SHAS or not SHA_PATTERN.fullmatch(value):
		raise BaselineError(f"{variable} must identify an existing commit with a complete SHA.")
	commit = _commit(value)
	if commit is None:
		raise BaselineError(f"The commit in {variable} is unavailable; fetch the complete Git history.")
	return commit


def resolve_baseline(environment: Mapping[str, str]) -> str | None:
	"""Return the baseline commit, or ``None`` when the complete tree needs a scan."""
	if environment.get("CI_COMMIT_TAG"):
		return None
	source = environment.get("CI_PIPELINE_SOURCE", "")
	if source == "merge_request_event":
		return _required_commit(
			environment.get("CI_MERGE_REQUEST_DIFF_BASE_SHA", "").strip(), "CI_MERGE_REQUEST_DIFF_BASE_SHA"
		)
	if source != "push" or not environment.get("CI_COMMIT_BRANCH"):
		return None

	previous = environment.get("CI_COMMIT_BEFORE_SHA", "").strip()
	if previous not in NULL_SHAS:
		return _required_commit(previous, "CI_COMMIT_BEFORE_SHA")

	default_branch = environment.get("CI_DEFAULT_BRANCH", "").strip()
	if not default_branch:
		raise BaselineError("CI_DEFAULT_BRANCH is required for the first branch push.")
	if environment["CI_COMMIT_BRANCH"] == default_branch:
		return None
	if _git("check-ref-format", f"refs/heads/{default_branch}").returncode:
		raise BaselineError("CI_DEFAULT_BRANCH is not a valid Git branch name.")

	default_reference = f"refs/remotes/origin/{default_branch}"
	if _commit(default_reference) is None:
		refspec = f"+refs/heads/{default_branch}:{default_reference}"
		if _git("fetch", "--no-tags", "origin", refspec).returncode:
			raise BaselineError("Unable to fetch the default branch from origin.")
		if _commit(default_reference) is None:
			raise BaselineError("The default branch is unavailable after fetching origin.")

	result = _git("merge-base", "HEAD", default_reference)
	if result.returncode == 1:
		# An orphan branch has no common ancestor; scanning everything remains safe.
		return None
	if result.returncode:
		raise BaselineError("Unable to calculate the merge base with the default branch.")
	return _required_commit(result.stdout.strip(), "the default-branch merge base")


def main() -> int:
	try:
		baseline = resolve_baseline(os.environ)
	except BaselineError as exc:
		print(f"CI baseline: {exc}", file=sys.stderr)
		return 1
	if baseline:
		print(baseline)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
