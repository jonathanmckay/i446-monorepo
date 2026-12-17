#!/usr/bin/env python3
"""d359-google-login.py — one-time sign-in for a d359-google-sync account.

    d359-google-login.py url   [account]    print the consent URL to open
    d359-google-login.py save <redirect URL or code> [account]

`save` trades the code Google appended to the redirect (the address bar of
the page that fails to load at localhost:8765) for a refresh token and
writes ~/files/i447/secrets/google-contacts/token-<account>.json (0600).
The OAuth client is client-<account>.json beside it. Nothing is printed
that is secret.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

SECRETS = Path.home() / "files/i447/secrets/google-contacts"
REDIRECT = "http://localhost:8765"
SCOPE = "https://www.googleapis.com/auth/contacts"


def client(account):
    return json.loads((SECRETS / f"client-{account}.json").read_text())["installed"]


def main(argv):
    if len(argv) < 2 or argv[1] not in ("url", "save"):
        sys.exit(__doc__)
    if argv[1] == "url":
        c = client(argv[2] if len(argv) > 2 else "gmail")
        print(c["auth_uri"] + "?" + urllib.parse.urlencode({
            "client_id": c["client_id"], "redirect_uri": REDIRECT, "response_type": "code",
            "scope": SCOPE, "access_type": "offline", "prompt": "select_account consent"}))
        return 0
    if len(argv) < 3:
        sys.exit(__doc__)
    account = argv[3] if len(argv) > 3 else "gmail"
    code = argv[2]
    if "code=" in code:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(code).query)["code"][0]
    c = client(account)
    data = urllib.parse.urlencode({"code": code, "client_id": c["client_id"], "client_secret": c["client_secret"],
                                   "redirect_uri": REDIRECT, "grant_type": "authorization_code"}).encode()
    tok = json.load(urllib.request.urlopen(urllib.request.Request(c["token_uri"], data=data), timeout=30))
    if not tok.get("refresh_token"):
        sys.exit("Google returned no refresh token; open the consent URL again (it forces a fresh consent)")
    out = SECRETS / f"token-{account}.json"
    out.write_text(json.dumps({"client_id": c["client_id"], "client_secret": c["client_secret"],
                               "refresh_token": tok["refresh_token"], "token_uri": c["token_uri"],
                               "scopes": tok.get("scope", "").split()}, indent=1))
    os.chmod(out, 0o600)
    print(f"saved {out} (scopes: {tok.get('scope')})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
