"""Checks on the workflow files that no unit test of the package can make."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


@pytest.mark.parametrize(
    ("workflow", "mode"), [("daily-post.yml", "build"), ("feedcheck.yml", "feedcheck")]
)
def test_steps_that_fetch_feeds_get_the_world_triathlon_key(workflow, mode):
    # The key sat in the repository secrets for months while the build step never
    # received it, so the source answered 401 on every run and only a log line
    # said so.
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    steps = [
        step
        for step in re.split(r"(?m)^      - ", text)
        if re.search(rf"triagent --mode {mode}\b", step)
    ]
    assert steps, f"{workflow} no longer runs --mode {mode}"
    for step in steps:
        assert (
            "WORLD_TRIATHLON_API_KEY: ${{ secrets.WORLD_TRIATHLON_API_KEY }}" in step
        )
