# cutlist

[![CI](https://github.com/Amarel-Taylor-Scott/cutlist/actions/workflows/ci.yml/badge.svg)](https://github.com/Amarel-Taylor-Scott/cutlist/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)

Turn a **declarative keep-list** — in/out timestamps carved out of one source
video — into a ready **ffmpeg** cut command, plus a timeline of where each kept
segment lands and a report of the **dropped gaps**. `cutlist` is a deterministic,
**pure-stdlib** planner: it never touches pixels, never probes the source, and
never hits the network. Only the final render needs ffmpeg.

Built for trimming and stitching social video (talks, demos, podcasts) down to
the moments worth keeping.

## Install

```bash
pip install cutlist        # or: pip install -e .
```

## Use

A cut-list says *which parts to keep*; everything between them is a gap that gets
dropped. Give segments inline with `--keep IN-OUT[=label]` (repeatable), or in a
file with one `START END [label]` per line.

```bash
# Inline keep-segments → a single frame-accurate ffmpeg command
cutlist plan --input talk.mp4 --output cut.mp4 \
             --keep 0:05-0:12=intro --keep 1:30-1:45=demo

# From a cut-list file, full JSON manifest (timeline + gaps + commands)
cutlist plan --input talk.mp4 --file examples/talk.cuts --format json

# Stream-copy extract-then-concat plan (fast, keyframe-accurate) instead
cutlist plan --input talk.mp4 --file examples/talk.cuts --mode concat --format ffmpeg

# A human timeline
cutlist plan --file examples/talk.cuts --format summary

# What got left on the cutting-room floor
cutlist gaps --file examples/talk.cuts --source-duration 3:00
```

The default `--mode filter` emits one `filter_complex` command (`trim`/`atrim` +
`concat`) that is **frame/sample-accurate** at the cost of a re-encode:

```text
ffmpeg -i talk.mp4 -filter_complex "[0:v]trim=start=5:end=12,setpts=PTS-STARTPTS[v0];[0:a]atrim=start=5:end=12,asetpts=PTS-STARTPTS[a0];[0:v]trim=start=90:end=105,setpts=PTS-STARTPTS[v1];[0:a]atrim=start=90:end=105,asetpts=PTS-STARTPTS[a1];[v0][a0][v1][a1]concat=n=2:v=1:a=1[outv][outa]" -map "[outv]" -map "[outa]" cut.mp4
```

`--mode concat` instead emits an extract-then-concat-demuxer plan that can
**stream-copy** (no re-encode, but cuts snap to the nearest keyframe).

### Timestamps

`SS`, `SS.mmm`, `MM:SS`, `MM:SS.mmm`, `HH:MM:SS`, or `HH:MM:SS.mmm` — or plain
seconds as a number. `1:30` is 90s; `01:02:03.250` is 3723.25s.

### Cut-list file format

```text
# examples/talk.cuts — keep three moments
0:05    0:18    hook
1:02    1:30    live demo
2:40    2:55    call to action
```

Blank lines and `#` comments are ignored; the label is the rest of the line.

## Model

A **segment** is a source `[start, end)` in seconds. The output is the segments
concatenated in list order, so `output_duration = Σ durations` (overlapping
keeps are emitted as written and counted twice). The **dropped gaps** are the
complement of the kept union within the source: leading and interior gaps are
always known; the trailing gap needs `--source-duration`.

## Develop

```bash
pip install -e ".[dev]"
pytest -q
```

Pure stdlib (`dataclasses`, `argparse`, `json`). No runtime dependencies.

## License

MIT — see [LICENSE](LICENSE).
