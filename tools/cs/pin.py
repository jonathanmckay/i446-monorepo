#!/usr/bin/env python3
"""Pinned Claude threads (2026-12-08, "mobile and CLI linking").

JM keeps two main threads open on both the laptop (cmux tabs on Straylight) and the phone
(Termius over Tailscale). Each is a tmux session on ix with a fixed name from PINS_FILE
(default `a` and `b`) running `pin loop <name>`. Both devices attach WITHOUT -d, so both stay
connected at once; tmux's `window-size latest` sizes the window to whichever was typed on last.

    pin                 status of every pin
    pin <name>          attach to it on ix (switch-client inside tmux), creating it if needed
    pin ensure          create any missing pin sessions (launchd com.jm.pins, every 10 min)
    pin loop <name>     what runs inside the pin's tmux: claude, resumed on the stored thread
    pin hook            SessionStart hook: inside a pin's tmux, record the session id
                        (a /clear mints a new id; a reboot must resume the new one)

On Straylight `cc a` / `cc b` (claude-tracked) bind the cmux tab and reattach to the pin on ix;
the phone's tmux picker lists the pins as their own keys.

State: ~/.local/state/jm/pins/<name> holds the thread's claude session id. The idle reaper
(scripts/reap-idle-claude.py) never reaps a session whose id is in there.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

PINS_FILE = Path(__file__).resolve().with_name('pins')            # synced: one name per line
STATE = Path.home() / '.local' / 'state' / 'jm' / 'pins'
CC = Path.home() / 'vault' / 'i447' / 'i446' / 'claude-tracked'
TMUX = shutil.which('tmux') or '/opt/homebrew/bin/tmux'


def names():
    try:
        return [l.split('#')[0].strip() for l in PINS_FILE.read_text().splitlines()
                if l.split('#')[0].strip()]
    except OSError:
        return []


def sid_of(name):
    try:
        return (STATE / name).read_text().strip()
    except OSError:
        return ''


def set_sid(name, sid):
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / name).write_text(sid + '\n')


def has_transcript(sid):
    return bool(sid) and bool(glob.glob(str(Path.home() / '.claude' / 'projects' / '*' / f'{sid}.jsonl')))


def alive(name):
    return subprocess.run([TMUX, 'has-session', '-t', f'={name}'], capture_output=True).returncode == 0


def ensure(name):
    if alive(name):
        return False
    me = Path(__file__).resolve()
    inner = f"exec /usr/bin/python3 {me} loop {name}"
    subprocess.run([TMUX, 'new-session', '-d', '-s', name, '-c', str(Path.home()),
                    f"zsh -lic '{inner}'"], check=False)
    return True


def loop(name):
    os.environ['CC_PIN'] = name
    while True:
        sid = sid_of(name)
        if has_transcript(sid):
            args = ['--resume', sid]
        else:
            sid = str(uuid.uuid4())
            set_sid(name, sid)
            args = ['--session-id', sid]
        os.chdir(Path.home())
        subprocess.run([str(CC), *args])
        print(f"\n📌 pin {name}: claude exited. Enter resumes this thread · n starts a fresh one")
        try:
            k = sys.stdin.read(1)
        except (KeyboardInterrupt, EOFError):
            k = ''
        if k.lower() == 'n':
            set_sid(name, '')


def attach(name):
    ensure(name)
    if os.environ.get('TMUX'):
        os.execvp(TMUX, [TMUX, 'switch-client', '-t', f'={name}'])
    os.execvp(TMUX, [TMUX, 'attach', '-t', f'={name}'])   # no -d: the other device stays on


def hook():
    """SessionStart: inside a pin's tmux, remember the session id. Silent, never fails."""
    try:
        pane = os.environ.get('TMUX_PANE')
        if not pane:
            return
        data = json.load(sys.stdin)
        sid = data.get('session_id', '')
        sess = subprocess.run([TMUX, 'display-message', '-p', '-t', pane, '#S'],
                              capture_output=True, text=True, timeout=3).stdout.strip()
        if sid and sess in names() and os.environ.get('CC_PIN') == sess:
            set_sid(sess, sid)
    except Exception:
        pass


def status():
    for n in names():
        sid = sid_of(n)
        print(f"{n}: {'up' if alive(n) else 'down'}  thread {sid[:8] or '-'}")


def main(argv):
    if not argv:
        return status()
    cmd = argv[0]
    if cmd == 'ensure':
        for n in names():
            if ensure(n):
                print(f'started pin {n}')
    elif cmd == 'loop' and len(argv) > 1:
        loop(argv[1])
    elif cmd == 'hook':
        hook()
    elif cmd in names():
        attach(cmd)
    else:
        print(f"pin: unknown '{cmd}'. Pins: {' '.join(names())} (edit {PINS_FILE})")
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]) or 0)
