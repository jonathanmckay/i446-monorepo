"""workspace-mcp with a one-sign-in-tab guard. Run with workspace-mcp's own venv python.

workspace-mcp calls webbrowser.open on EVERY tool call for an account it has
no credentials for. Unattended on ix that left a new Google sign-in tab in
Chrome per call (2026-11-29: 6 tabs, ~1 GB each; see lib/signin_tabs.py).

This wraps auth.google_auth.start_auth_flow, the single place a tab is opened:
  * our sign-in tab already open and < STATE_TTL old -> raise
    GoogleAuthenticationError (the tool call fails; no new tab);
  * our tab older than STATE_TTL -> its OAuth state has expired (workspace-mcp
    keeps state 600 s), so close it and open exactly one fresh tab;
  * otherwise open as usual and record when.
A lock serialises check + open + mark so concurrent calls can't open two.
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "i446-monorepo" / "lib"))
import signin_tabs as st  # noqa: E402

import auth.google_auth as ga  # noqa: E402  (does not import core.server/main)

NAME = "workspace-mcp"
STATE_TTL = 600  # auth/oauth21_session_store.py: expires_in_seconds=600
# Only tabs whose OAuth redirect is workspace-mcp's callback (localhost:8000);
# other Google sign-ins on the machine are none of our business.
NEEDLES = ["accounts.google.com",
           ("localhost%3A8000", "localhost:8000", "localhost%253A8000")]

CREDS = Path.home() / ".google_workspace_mcp" / "credentials"
RESET = ("python3 ~/i446-monorepo/lib/signin_tabs.py reset workspace-mcp "
         "accounts.google.com localhost%3A8000")

_orig = ga.start_auth_flow
_lock = asyncio.Lock()


def _signed_in_since(email: str | None, t: float) -> bool:
    """That account's credentials file written after its tab opened = the
    sign-in completed. Only that account's file: every other account's file is
    rewritten on each token refresh (2026-11-29: a refresh for m5c7 cleared
    the marker and let a second tab open)."""
    if not email:
        return False
    try:
        return (CREDS / f"{email}.json").stat().st_mtime > t
    except OSError:
        return False


def _marked_email() -> str | None:
    try:
        import json
        return json.loads(st._marker(NAME).read_text()).get("email")
    except (OSError, ValueError):
        return None


async def guarded_start_auth_flow(*args, **kwargs):
    async with _lock:
        opened = st.marked_at(NAME)
        if opened is not None and _signed_in_since(_marked_email(), opened):
            st.clear(NAME)
            opened = None
        tabs = await asyncio.to_thread(st.scan, NEEDLES)
        verdict = st.decide(tabs, opened, time.time(), STATE_TTL)
        if verdict == st.REFUSE:
            since = time.strftime("%m-%d %H:%M", time.localtime(opened)) if opened else "?"
            raise ga.GoogleAuthenticationError(
                f"Refusing: a Google sign-in tab from workspace-mcp has been open in Chrome on ix "
                f"since {since}. Not opening another (max one). Finish it within 10 minutes of "
                f"opening, or close it and run `{RESET}` to allow one fresh tab.")
        if verdict == st.REPLACE:
            await asyncio.to_thread(st.close, NEEDLES)
        result = await _orig(*args, **kwargs)
        st.mark(NAME, email=kwargs.get("user_google_email"))
        return result


ga.start_auth_flow = guarded_start_auth_flow  # before main() imports core.server

if __name__ == "__main__":
    from main import main
    sys.exit(main())
