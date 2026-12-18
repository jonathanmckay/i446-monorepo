"""anki_link's pure parts (2026-12-18): the plain-text card the phone draws,
and the subprocess wrapper. No collection, no network."""
import subprocess
import types

import anki_link

FRONT = ('<style>.card {\n color: black;\n}\nhr { border: none; }</style><div class="card">\n<b>糗</b><br>\n'
         '昨天我把晚饭煮成了<span class="cloze" data-cloze="糗" data-ordinal="1">[...]</span>\n</div>')
BACK = ('<style>.card {}</style><div class="card">\n<b>糗</b> — mushy &amp; sticky<br>\n'
        '<i>昨天我把晚饭煮成了<span class="cloze">糗</span></i>\n\n<hr>\n<b>拼音:</b> qiǔ<br>\n'
        '<b>搭配:</b> ~粮, ~饵\n</div>[sound:a.mp3]')


def test_plain_keeps_the_text_one_line_per_break_and_drops_css_and_sound():
    assert anki_link.plain(FRONT) == "糗\n昨天我把晚饭煮成了[...]"
    assert anki_link.plain(BACK) == "糗 — mushy & sticky\n昨天我把晚饭煮成了糗\n拼音: qiǔ\n搭配: ~粮, ~饵"
    assert anki_link.plain("a\nb<script>x()</script> c") == "a b c"   # a source newline is not a break
    assert anki_link.plain("") == ""


def test_call_reports_exit_code_and_bad_json(monkeypatch):
    run = lambda rc, out, err="": lambda *a, **k: types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)
    monkeypatch.setattr(subprocess, "run", run(0, '{"sync": "in sync"}'))
    assert anki_link.call("finish") == (True, {"sync": "in sync"})
    monkeypatch.setattr(subprocess, "run", run(1, "", "Traceback\nanki_link: not logged in"))
    assert anki_link.call("session") == (False, {"error": "anki_link: not logged in"})
    monkeypatch.setattr(subprocess, "run", run(0, "not json"))
    assert anki_link.call("session")[0] is False
