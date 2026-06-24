"""cutlist core + CLI tests — pure stdlib, offline, deterministic."""

from __future__ import annotations

import contextlib
import io
import json

import pytest

from cutlist import cli
from cutlist.core import (
    Segment,
    dropped_gaps,
    ffmpeg_concat,
    ffmpeg_filter_complex,
    format_timestamp,
    kept_union,
    overlaps,
    parse_cutlist_text,
    parse_keep,
    parse_timestamp,
    timeline,
    total_duration,
)


# ---- timestamps -----------------------------------------------------------

def test_parse_timestamp_forms():
    assert parse_timestamp("90") == 90.0
    assert parse_timestamp("90.5") == 90.5
    assert parse_timestamp("1:30") == 90.0
    assert parse_timestamp("1:30.5") == 90.5
    assert parse_timestamp("01:02:03") == 3723.0
    assert parse_timestamp("01:02:03.250") == 3723.25
    assert parse_timestamp(12) == 12.0


def test_parse_timestamp_rejects_bad():
    for bad in ("", "  ", "1:2:3:4", "ab", "-5", "1:-2"):
        with pytest.raises(ValueError):
            parse_timestamp(bad)


def test_format_timestamp_and_roundtrip():
    assert format_timestamp(5.0) == "00:00:05.000"
    assert format_timestamp(3723.25) == "01:02:03.250"
    for sec in (0.0, 5.0, 90.5, 3723.25, 119.999):
        assert abs(parse_timestamp(format_timestamp(sec)) - sec) < 1e-3


# ---- segments & parsing ---------------------------------------------------

def test_segment_validation():
    assert Segment(1.0, 2.0).duration == 1.0
    with pytest.raises(ValueError):
        Segment(2.0, 1.0).validated()
    with pytest.raises(ValueError):
        Segment(5.0, 5.0).validated()
    with pytest.raises(ValueError):
        Segment(-1.0, 2.0).validated()


def test_parse_keep():
    s = parse_keep("0:05-0:12=intro")
    assert (s.start, s.end, s.label) == (5.0, 12.0, "intro")
    s2 = parse_keep("00:01:30-00:01:45")
    assert (s2.start, s2.end, s2.label) == (90.0, 105.0, "")
    with pytest.raises(ValueError):
        parse_keep("0:05")  # missing -OUT


def test_parse_cutlist_text():
    text = """
    # comment
    0:05  0:12  intro
    1:30  1:45  the big reveal
    90    105
    """
    segs = parse_cutlist_text(text)
    assert len(segs) == 3
    assert segs[0].label == "intro"
    assert segs[1].label == "the big reveal"  # label keeps spaces
    assert (segs[2].start, segs[2].end) == (90.0, 105.0)
    with pytest.raises(ValueError):
        parse_cutlist_text("0:05")  # only one column


# ---- analysis -------------------------------------------------------------

def test_timeline_and_total():
    segs = [Segment(5, 12, "a"), Segment(90, 105, "b")]
    assert total_duration(segs) == 7 + 15
    tl = timeline(segs)
    assert tl[0]["out_start"] == 0.0 and tl[0]["out_end"] == 7.0
    assert tl[1]["out_start"] == 7.0 and tl[1]["out_end"] == 22.0
    assert tl[1]["in_ts"] == "00:01:30.000"


def test_kept_union_merges_overlaps():
    segs = [Segment(0, 10), Segment(8, 15), Segment(20, 25)]
    assert kept_union(segs) == [(0.0, 15.0), (20.0, 25.0)]


def test_overlaps_detection():
    assert overlaps([Segment(0, 10), Segment(8, 12)]) == [(0, 1)]
    assert overlaps([Segment(0, 10), Segment(10, 20)]) == []  # touching is not overlap
    assert overlaps([Segment(0, 5), Segment(6, 9)]) == []


def test_dropped_gaps():
    segs = [Segment(5, 12), Segment(20, 25)]
    # no source duration → leading + interior gaps only
    assert dropped_gaps(segs) == [
        {"start": 0.0, "end": 5.0, "duration": 5.0},
        {"start": 12.0, "end": 20.0, "duration": 8.0},
    ]
    # with source duration → trailing gap too
    g = dropped_gaps(segs, source_duration=30.0)
    assert g[-1] == {"start": 25.0, "end": 30.0, "duration": 5.0}


def test_dropped_gaps_complement_of_kept():
    segs = [Segment(5, 12), Segment(8, 20), Segment(40, 50)]
    src = 60.0
    kept = sum(b - a for a, b in kept_union(segs))
    dropped = sum(x["duration"] for x in dropped_gaps(segs, src))
    assert abs(kept + dropped - src) < 1e-6


# ---- ffmpeg emitters ------------------------------------------------------

def test_filter_complex_tokens():
    cmd = ffmpeg_filter_complex([Segment(5, 12), Segment(90, 105)], "talk.mp4", "cut.mp4")
    for tok in ("ffmpeg", "talk.mp4", "cut.mp4", "trim=start=5:end=12",
                "atrim=start=90:end=105", "concat=n=2:v=1:a=1", '-map "[outv]"',
                '-map "[outa]"'):
        assert tok in cmd, tok


def test_filter_complex_no_audio():
    cmd = ffmpeg_filter_complex([Segment(0, 3)], audio=False)
    assert "concat=n=1:v=1:a=0" in cmd
    assert "atrim" not in cmd
    assert '-map "[outa]"' not in cmd


def test_filter_complex_requires_segments():
    with pytest.raises(ValueError):
        ffmpeg_filter_complex([])


def test_concat_plan_structure():
    plan = ffmpeg_concat([Segment(5, 12), Segment(90, 105)], "talk.mp4", "cut.mp4", copy=True)
    assert plan["copy"] is True
    assert len(plan["extract"]) == 2
    assert "-ss 5 -to 12" in plan["extract"][0]
    assert "-c copy" in plan["extract"][0]
    assert plan["list_content"] == "file 'part000.mp4'\nfile 'part001.mp4'"
    assert "concat" in plan["concat"] and "cut.mp4" in plan["concat"]


def test_concat_reencode_codec():
    plan = ffmpeg_concat([Segment(0, 3)], copy=False)
    assert "libx264" in plan["extract"][0]


# ---- CLI ------------------------------------------------------------------

def _run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(argv)
    return rc, buf.getvalue()


def test_cli_plan_ffmpeg():
    rc, out = _run(["plan", "--input", "talk.mp4", "--output", "cut.mp4",
                    "--keep", "0:05-0:12=intro", "--keep", "1:30-1:45"])
    assert rc == 0
    assert out.startswith("ffmpeg -i talk.mp4")
    assert "concat=n=2" in out


def test_cli_plan_json_roundtrips():
    rc, out = _run(["plan", "--keep", "0:05-0:12", "--keep", "1:30-1:45",
                    "--source-duration", "3:00", "--format", "json"])
    assert rc == 0
    doc = json.loads(out)
    assert doc["n_segments"] == 2
    assert doc["output_duration"] == 7 + 15
    assert doc["source_duration"] == 180.0
    assert len(doc["timeline"]) == 2
    assert doc["dropped_gaps"][-1]["end"] == 180.0


def test_cli_plan_concat_mode():
    rc, out = _run(["plan", "--keep", "0:05-0:12", "--mode", "concat", "--format", "ffmpeg"])
    assert rc == 0
    assert "-f concat -safe 0" in out
    assert "part000.mp4" in out


def test_cli_gaps():
    rc, out = _run(["gaps", "--keep", "0:05-0:12", "--keep", "0:20-0:25",
                    "--source-duration", "0:30"])
    assert rc == 0
    assert "dropped" in out
    assert "00:00:00.000" in out  # leading gap


def test_cli_no_segments_errors():
    with pytest.raises(SystemExit):
        cli.main(["plan"])


def test_cli_version():
    rc, out = _run(["version"])
    assert rc == 0
    assert out.strip().count(".") == 2  # semver


def test_cli_file_input(tmp_path):
    p = tmp_path / "x.cuts"
    p.write_text("0:05 0:12 intro\n1:30 1:45 demo\n", encoding="utf-8")
    rc, out = _run(["plan", "--file", str(p), "--format", "summary"])
    assert rc == 0
    assert "2 segment(s)" in out
    assert "intro" in out
