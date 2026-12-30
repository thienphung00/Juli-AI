"""apiwatch's weekly snapshot PR is never auto train-labelled (owner D833, 2026-12-30).

apiwatch stays. Once `fasttrack/optimize-product` is the default branch its weekly PR
(`apiwatch/<date>`) targets the deploy branch, so these pins keep that PR out of the
deploy train: the workflow never adds `train:ready`, the train never looks a batch up
by that head, and candidate selection skips an unlabelled PR. No network: the train's
own test doubles stand in for the GitHub API.
"""

from __future__ import annotations

import re
import shlex
import urllib.parse
from pathlib import Path
from typing import Any

import yaml

from tests.unit.test_fasttrack_w52_train import FakeApi, _pr, train

REPO = Path(__file__).resolve().parents[2]
APIWATCH = REPO / ".github" / "workflows" / "apiwatch.yml"
APIWATCH_HEAD = "apiwatch/2026-12-30"
LABEL_FLAGS = ("--label", "--add-label")


def _run_lines() -> list[str]:
    """Every shell line of every `run:` block, backslash continuations joined."""
    workflow = yaml.safe_load(APIWATCH.read_text(encoding="utf-8"))
    lines: list[str] = []
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            block = str(step.get("run", ""))
            lines.extend(block.replace("\\\n", " ").splitlines())
    assert lines, "apiwatch.yml has no run blocks; this guard has lost its subject"
    return lines


def _label_values(line: str) -> list[str]:
    tokens = shlex.split(line, comments=True)
    values = []
    for i, tok in enumerate(tokens):
        for flag in LABEL_FLAGS:
            if tok == flag and i + 1 < len(tokens):
                values.append(tokens[i + 1])
            elif tok.startswith(flag + "="):
                values.append(tok.split("=", 1)[1])
    return values


def test_apiwatch_workflow_never_adds_the_train_label() -> None:
    text = APIWATCH.read_text(encoding="utf-8")
    assert "train:ready" not in text and "train%3Aready" not in text

    saw_label_flag = False
    for line in _run_lines():
        if line.lstrip().startswith("#"):
            continue
        for value in _label_values(line):
            saw_label_flag = True
            assert value == "apiwatch", f"label {value!r} added by: {line.strip()}"
        # the labels API (gh api .../labels, POST) is how the train itself labels a PR
        assert not re.search(r"\bgh\s+api\b.*\blabels?\b", line), line.strip()
        assert not re.search(r"/issues/[^ ]*/labels", line), line.strip()
        # no label of any kind on a PR: gh pr create / edit take no label flag at all
        if re.search(r"\bgh\s+pr\s+(create|edit)\b", line):
            assert not _label_values(line), line.strip()
    assert saw_label_flag, "expected the `apiwatch` issue label flags; the parser saw none"


class _GitHubPulls(FakeApi):
    """The train's FakeApi, but the pulls query filters by head and base like GitHub does."""

    def __call__(self, method: str, path: str, body: Any = None):
        if method == "GET" and "/pulls?" in path:
            self.calls.append((method, path, body))
            query = urllib.parse.parse_qs(path.split("?", 1)[1])
            head = query["head"][0]
            base = query["base"][0]
            return [
                p for p in self.prs if f"o:{p['head']['ref']}" == head and p["base"]["ref"] == base
            ]
        return super().__call__(method, path, body)


def test_find_batch_pr_queries_the_batch_head_and_never_returns_an_apiwatch_pr() -> None:
    api = _GitHubPulls(prs=[_pr(77, label=False, ref=APIWATCH_HEAD)])
    assert train.find_batch_pr(api, "o/r", "fasttrack/batch-1230-x") is None
    query = next(p for m, p, _ in api.calls if "/pulls?" in p)
    params = urllib.parse.parse_qs(query.split("?", 1)[1])
    assert params["head"] == ["o:fasttrack/batch-1230-x"]
    assert params["base"] == [train.DEPLOY_BRANCH]
    # the control: the same double does find a PR whose head is the asked batch
    api = _GitHubPulls(prs=[_pr(77, label=False, ref=APIWATCH_HEAD), _pr(78)])
    assert train.find_batch_pr(api, "o/r", "fasttrack/batch-78") == 78


def test_candidate_selection_leaves_out_an_unlabelled_apiwatch_pr() -> None:
    apiwatch = _pr(77, label=False, ref=APIWATCH_HEAD)
    prs = [apiwatch, _pr(80)]

    def trusted(n: int) -> tuple[bool, str]:  # the label check must not even be reached
        return True, ""

    cands, notes = train.select_candidates(prs, "o/r", [], trusted)
    assert [p["number"] for p in cands] == [80]

    # named by number or by head branch, it is still not a candidate
    for named in ("77", APIWATCH_HEAD):
        cands, notes = train.select_candidates(prs, "o/r", [named], trusted)
        assert cands == []
        assert notes == [f"{named}: not an open train:ready PR into {train.DEPLOY_BRANCH}"]
