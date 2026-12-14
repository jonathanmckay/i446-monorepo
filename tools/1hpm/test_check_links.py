"""/1hpm link check (2026-12-14). The CSO on the 12/6 update: "That GTA slide
link doesn't work, seems broken
(http://2026-12-06-hpm-v2-assets/gta-vi-warroom-source.pptx)". The draft linked
a file beside it; every link in an update must be a URL a recipient can open."""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_links as cl  # noqa: E402


@pytest.mark.parametrize("target", [
    "https://microsoft.sharepoint.com/:p:/t/xbox/EaBc?e=1#slide=9",
    "https://xbox.slack.com/archives/C01/p1765300000000000",
    "http://aka.ms/gta-warroom",
    "https://example.com/a_(b).pptx",
    "mailto:someone@example.com",
    "#progress",
])
def test_links_a_recipient_can_open(target):
    assert cl.problem(target) is None


@pytest.mark.parametrize("target, why", [
    ("2026-12-06-hpm-v2-assets/gta-vi-warroom-source.pptx", "local path"),
    ("../../../../z_asts/h335--hpm-v2--gta-vi-warroom-source.pptx", "local path"),
    ("/Users/mckay/Library/CloudStorage/OneDrive-Microsoft/GTA VI Warroom.pptx", "local path"),
    ("2026-12-06-sources.md", "local path"),
    ("http://2026-12-06-hpm-v2-assets/gta-vi-warroom-source.pptx", "not a site"),   # what the CSO received
    ("file:///Users/mckay/deck.pptx", "file:"),
    ("obsidian://open?vault=vault&file=hpm", "obsidian:"),
    ("http://localhost:5558/2s", "this machine"),
    ("http://ix.local:8771/mcp", "this machine"),
    ("", "empty"),
])
def test_links_that_die_outside_the_vault(target, why):
    assert why in cl.problem(target)


def test_finds_every_link_form_and_leaves_images_and_code_alone():
    text = "\n".join([
        "- **GTA VI Warroom** [Source deck, slides 1, 9](../z_asts/deck.pptx) and [Slack](https://xbox.slack.com/archives/C1/p1)",
        "![chart](2026-12-06-hpm-v2-assets/chart.png)",                  # an image: embedded on export
        "![](data:image/png;base64,iVBORw0KGgo=)",
        "Digest: `2026-12-06-sources.md`",                               # code, not a link
        "[deck]: 2026-12-06-hpm-v2-assets/deck.pptx",
        '<a href="file:///tmp/x.pptx">x</a> <obsidian://open?file=a>',
        "```",
        "[inside a fence](local.md)",
        "```",
        "[two](a.md) [links](https://example.com/ok) [here](b.md)",
    ])
    got = [(n, target) for n, _label, target, _why in cl.bad_links(text)]
    assert got == [(1, "../z_asts/deck.pptx"), (5, "2026-12-06-hpm-v2-assets/deck.pptx"),
                   (6, "file:///tmp/x.pptx"), (6, "obsidian://open?file=a"), (10, "a.md"), (10, "b.md")]


def test_cli_exits_1_on_a_bad_link_and_0_when_clean(tmp_path):
    bad, good = tmp_path / "hpm v2.md", tmp_path / "hpm v3.md"
    bad.write_text("[Source deck](assets/deck.pptx)\n", encoding="utf-8")
    good.write_text("[Source deck](https://microsoft.sharepoint.com/x)\n", encoding="utf-8")
    run = lambda p: subprocess.run([sys.executable, str(HERE / "check_links.py"), str(p)], capture_output=True, text=True)
    r = run(bad)
    assert r.returncode == 1 and "hpm v2.md:1" in r.stdout and "local path" in r.stdout
    r = run(good)
    assert r.returncode == 0 and r.stdout.strip() == "hpm v3.md: links ok"
