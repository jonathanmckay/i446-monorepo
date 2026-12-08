"""Regression test (2026-12-08): agents filed "Review draft: ..." tasks for
two Gmail drafts with no link, so JM could not open them from dtd. The
hygiene check now flags review/approve tasks with no URL in name or
description."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).parent

with patch.dict("os.environ", {"TODOIST_API_KEY": "test-key"}):
    spec = importlib.util.spec_from_file_location(
        "todoist_hygiene_check", HERE / "todoist-hygiene-check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)


def test_review_draft_without_link_is_flagged():
    task = {"content": "Review draft: Mom (Kelly Hull) capital account (5) [10]",
            "description": "Gmail draft to kellyh0802@yahoo.com. $150k commit."}
    assert m.review_missing_link(task)


def test_review_with_link_in_description_passes():
    task = {"content": "Review draft: Mom capital account (5) [10]",
            "description": "[Gmail draft](https://mail.google.com/mail/u/x/#all/1a2)\n\nctx"}
    assert not m.review_missing_link(task)


def test_review_with_inline_name_link_passes():
    task = {"content": "review retention deck [(link)](https://outlook.cloud.microsoft/x) (20) [15]",
            "description": ""}
    assert not m.review_missing_link(task)


def test_obsidian_link_counts():
    task = {"content": "Approve signals proposal (10) [20]",
            "description": "[Proposal](obsidian://open?vault=vault&file=m5x2%2Fx)"}
    assert not m.review_missing_link(task)


def test_non_review_task_ignored():
    task = {"content": "Text Mom: need 2025 tax info (2) [5]", "description": ""}
    assert not m.review_missing_link(task)
