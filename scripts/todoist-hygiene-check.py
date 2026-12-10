#!/usr/bin/env python3
"""
Check Todoist tasks for missing hygiene fields.

Reports tasks missing:
- Labels (tags)
- Duration (time estimate)
- 分 estimate (N) in content
- Due date
- A link, on review tasks ("Review draft: ...", "Approve ..."): JM must be
  able to open the thing under review from dtd (added 2026-12-08)
"""

import os
import sys
import re
import time

try:
    import requests
except ImportError:
    print("Error: requests library not found. Install with: pip install requests")
    sys.exit(1)

TODOIST_API_KEY = os.environ.get("TODOIST_API_KEY")
if not TODOIST_API_KEY:
    print("Error: TODOIST_API_KEY environment variable not set")
    sys.exit(1)

TODOIST_API_BASE = "https://api.todoist.com/api/v1"
HEADERS = {
    "Authorization": f"Bearer {TODOIST_API_KEY}",
    "Content-Type": "application/json"
}


def _get_with_retry(url, params, max_attempts=4):
    """GET with retry on transient Todoist 5xx errors (seen 2026-08-21: a bare
    503 killed the scheduled hygiene-check run with no retry). Exponential
    backoff, same shape as refresh-cache.py's per-label fallback for the
    same failure class."""
    for attempt in range(1, max_attempts + 1):
        response = requests.get(url, headers=HEADERS, params=params)
        if response.status_code < 500 or attempt == max_attempts:
            response.raise_for_status()
            return response
        time.sleep(2 ** (attempt - 1))


def get_all_tasks():
    """Get all active tasks from Todoist, handling pagination."""
    all_tasks = []
    cursor = None
    while True:
        params = {"limit": 200}
        if cursor:
            params["cursor"] = cursor
        response = _get_with_retry(f"{TODOIST_API_BASE}/tasks", params)
        data = response.json()
        # v1 API returns {"results": [...], "next_cursor": "..."}
        if isinstance(data, list):
            return data
        all_tasks.extend(data.get("results", data.get("items", [])))
        cursor = data.get("next_cursor")
        if not cursor:
            break
    return all_tasks


def has_fen_estimate(content):
    """Check if task content has (N) time estimate."""
    return bool(re.search(r'\(\d+\)', content))


REVIEW_RE = re.compile(r'^\W*(review|approve|proofread|sign off)\b', re.I)
LINK_RE = re.compile(r'(https?://|obsidian://)\S+')


def review_missing_link(task):
    """A review/approve task whose name and description carry no URL.

    dtd opens links from name + description only, so a "Review draft: X"
    task without one leaves JM hunting for the draft (2026-12-08: two
    capital-account drafts were filed with no Gmail link).
    """
    content = task.get("content", "")
    if not REVIEW_RE.search(content):
        return False
    text = content + "\n" + (task.get("description") or "")
    return not LINK_RE.search(text)


GMAIL_LINK_RE = re.compile(r'https://mail\.google\.com/\S+')
DRAFT_TASK_RE = re.compile(r'^\W*review\s+draft\b', re.I)


def draft_link_misses_drafts(task):
    """A "Review draft" task whose Gmail link can't open the draft.

    2026-12-09: the Kelly Hull capital-account task linked
    .../#all/<id>. Gmail's All Mail view never lists drafts, so a
    standalone draft opened to nothing. Draft links must go through
    #drafts (…/#drafts?compose=<message id>).
    """
    if not DRAFT_TASK_RE.search(task.get("content", "")):
        return False
    text = task.get("content", "") + "\n" + (task.get("description") or "")
    links = GMAIL_LINK_RE.findall(text)
    return bool(links) and not any("#drafts" in u for u in links)


def check_tasks():
    """Check all tasks for missing hygiene fields."""
    tasks = get_all_tasks()

    violations = {
        "missing_labels": [],
        "missing_duration": [],
        "missing_fen": [],
        "missing_due": [],
        "review_no_link": [],
        "draft_link_not_drafts": [],
    }

    for task in tasks:
        content = task["content"]
        task_info = f"  - {content}"

        if not task.get("labels"):
            violations["missing_labels"].append(task_info)

        if not task.get("duration"):
            violations["missing_duration"].append(task_info)

        if not has_fen_estimate(content):
            violations["missing_fen"].append(task_info)

        if not task.get("due"):
            violations["missing_due"].append(task_info)

        if review_missing_link(task):
            violations["review_no_link"].append(task_info)

        if draft_link_misses_drafts(task):
            violations["draft_link_not_drafts"].append(task_info)

    # Print report
    total_tasks = len(tasks)
    has_violations = False

    print(f"Checked {total_tasks} tasks\n")

    for label, desc in [
        ("missing_labels", "Missing labels (tags)"),
        ("missing_duration", "Missing duration (time)"),
        ("missing_fen", "Missing 分 estimate (N)"),
        ("missing_due", "Missing due date"),
        ("review_no_link", "Review task with no link to the thing under review"),
        ("draft_link_not_drafts", "Review-draft task whose Gmail link isn't a #drafts link"),
    ]:
        count = len(violations[label])
        if count > 0:
            has_violations = True
            print(f"{desc}: {count}")
            for task_info in violations[label]:
                print(task_info)
            print()

    if not has_violations:
        print("All tasks pass hygiene checks.")

    return has_violations


if __name__ == "__main__":
    try:
        check_tasks()
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)
