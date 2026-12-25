"""Pruebas: python -m pytest scripts/test_download_big_bang_transcripts.py"""

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import download_big_bang_transcripts as d  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "s01e01.html"


def test_parse_and_slug_examples():
    cases = {
        "Series 01 Episode 01 \u2013 Pilot Episode": "s01e01-pilot.md",
        "Series 06 Episode 14 \u2013 The Cooper/Kripke Inversion": "s06e14-cooper-kripke-inversion.md",
        "Series 10 Episode 03 -The Dependence Transcendence": "s10e03-dependence-transcendence.md",
        "Series 04 Episode 08 \u2013 The 21 Second Excitation": "s04e08-21-second-excitation.md",
        "Series 05 Episode 12 \u2013 The Shiny Trinket Maneouvre": "s05e12-shiny-trinket-maneouvre.md",
    }
    for title, expected in cases.items():
        s, e, name = d.parse_title(title)
        assert d.Episode(s, e, name, "x").filename == expected


def test_all_csv_rows_parse_and_names_unique():
    episodes, problems = d.read_episodes(d.DEFAULT_CSV)
    assert problems == []
    names = [e.filename for e in episodes]
    assert len(names) == len(set(names)) == 231


def test_pilot_conversion_matches_reference_structure():
    ep = d.Episode(1, 1, "Pilot Episode", "x")
    md = d.html_to_markdown(FIXTURE.read_text(encoding="utf-8"), ep)
    assert md.startswith("# The Big Bang Theory \u2014 Series 01, Episode 01: Pilot Episode\n")
    assert "*Written by Chuck Lorre and Bill Prady*" in md
    assert "## Scene: A corridor at a sperm bank." in md
    assert "**Leonard:** *(mouths back)* I don\u2019t know." in md
    assert "*(They sit and begin to fill in forms)*" in md
    assert "Share on Facebook" not in md


def test_empty_content_is_error():
    html = '<div class="entrytext"><p>Sheldon: hi</p></div>'
    try:
        d.html_to_markdown(html, d.Episode(1, 1, "x", "x"))
    except ValueError:
        return
    raise AssertionError("debia fallar por contenido corto")


def test_404_logged_and_rerun_skips(tmp_path):
    csv_path = tmp_path / "links.csv"
    csv_path.write_text(
        "Title,Link\nSeries 01 Episode 01 \u2013 Pilot Episode,http://a/ok\n"
        "Series 01 Episode 02 \u2013 The Big Bran Hypothesis,http://a/missing\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    html = FIXTURE.read_text(encoding="utf-8")

    def fake_fetch(url, session):
        if url.endswith("missing"):
            raise RuntimeError("HTTP 404")
        return html

    with mock.patch.object(d, "fetch", fake_fetch), mock.patch.object(d, "PAUSE_SECONDS", 0):
        assert d.main(["--csv", str(csv_path), "--out", str(out)]) == 1
        assert (out / "s01e01-pilot.md").exists()
        assert "S01E02 | http://a/missing | HTTP 404" in (out / "_errors.log").read_text(encoding="utf-8")

        calls = []
        with mock.patch.object(d, "fetch", lambda u, s: calls.append(u) or (_ for _ in ()).throw(RuntimeError("HTTP 404"))):
            d.main(["--csv", str(csv_path), "--out", str(out)])
        assert calls == ["http://a/missing"]  # el Pilot existente se omite
