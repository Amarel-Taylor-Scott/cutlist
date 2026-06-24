"""cutlist CLI — turn a declarative keep-list into an ffmpeg cut + timeline.

  # Inline keep-segments (IN-OUT, optional =label) → a ready ffmpeg command
  cutlist plan --input talk.mp4 --output cut.mp4 \\
               --keep 0:05-0:12=intro --keep 1:30-1:45=demo

  # From a cut-list file, full JSON manifest (timeline + gaps + commands)
  cutlist plan --input talk.mp4 --file talk.cuts --format json

  # Stream-copy extract-then-concat plan instead of a re-encode
  cutlist plan --input talk.mp4 --file talk.cuts --mode concat --format ffmpeg

  # What got left on the cutting-room floor
  cutlist gaps --file talk.cuts --source-duration 3:00

Pure stdlib. Planning never touches pixels or the network; only rendering needs ffmpeg.
"""

from __future__ import annotations

import argparse
import json
import sys

from .core import (
    Segment,
    dropped_gaps,
    ffmpeg_concat,
    ffmpeg_filter_complex,
    format_timestamp,
    overlaps,
    parse_cutlist_text,
    parse_keep,
    parse_timestamp,
    timeline,
    total_duration,
)

try:
    from .__version__ import __version__
except Exception:  # pragma: no cover
    __version__ = "0.0.0"


def _collect_segments(a: argparse.Namespace) -> list[Segment]:
    """Gather segments from --file (file order) then --keep (CLI order)."""
    segs: list[Segment] = []
    if getattr(a, "file", None):
        with open(a.file, encoding="utf-8") as fh:
            segs.extend(parse_cutlist_text(fh.read()))
    for spec in getattr(a, "keep", None) or []:
        segs.append(parse_keep(spec))
    if not segs:
        raise SystemExit("error: no segments — pass --keep IN-OUT and/or --file PATH")
    return segs


def _concat_script(plan: dict) -> str:
    lines = [f"# extract-then-concat plan (copy={plan['copy']})"]
    lines.extend(plan["extract"])
    lines.append(f"# write {plan['list_file']}:")
    lines.extend(f"#   {ln}" for ln in plan["list_content"].splitlines())
    lines.append(plan["concat"])
    return "\n".join(lines)


def cmd_plan(a: argparse.Namespace) -> int:
    segs = _collect_segments(a)
    src_dur = parse_timestamp(a.source_duration) if a.source_duration else None
    tl = timeline(segs)
    total = total_duration(segs)

    if a.mode == "concat":
        plan = ffmpeg_concat(segs, a.input, a.output, copy=not a.reencode)
        command_text = _concat_script(plan)
    else:
        command_text = ffmpeg_filter_complex(segs, a.input, a.output, audio=not a.no_audio)
        plan = {"filter_complex": command_text}

    if a.format == "ffmpeg":
        dups = overlaps(segs)
        if dups:
            print(f"# note: {len(dups)} overlapping source range(s); "
                  f"each kept copy is emitted as written", file=sys.stderr)
        print(command_text)
    elif a.format == "json":
        doc = {
            "input": a.input,
            "output": a.output,
            "mode": a.mode,
            "n_segments": len(segs),
            "output_duration": round(total, 6),
            "output_duration_ts": format_timestamp(total),
            "source_duration": src_dur,
            "timeline": tl,
            "dropped_gaps": dropped_gaps(segs, src_dur),
            "overlaps": overlaps(segs),
            "ffmpeg": plan,
        }
        print(json.dumps(doc, indent=2))
    else:  # summary
        print(f"{len(segs)} segment(s) → output {format_timestamp(total)} ({total:g}s), mode={a.mode}")
        for row in tl:
            tag = f"  {row['label']}" if row["label"] else ""
            print(f"  [{row['i']}] {row['in_ts']}–{row['out_ts']}  "
                  f"→ {row['out_start']:.3f}s ({row['duration']:g}s){tag}")
        dups = overlaps(segs)
        if dups:
            print(f"  ! overlapping source ranges: {dups}")
    return 0


def cmd_gaps(a: argparse.Namespace) -> int:
    segs = _collect_segments(a)
    src_dur = parse_timestamp(a.source_duration) if a.source_duration else None
    kept = total_duration(segs)
    gaps = dropped_gaps(segs, src_dur)

    if a.format == "json":
        print(json.dumps({
            "source_duration": src_dur,
            "kept_duration": round(kept, 6),
            "dropped_duration": round(sum(g["duration"] for g in gaps), 6),
            "gaps": gaps,
        }, indent=2))
        return 0

    print(f"kept {format_timestamp(kept)} across {len(segs)} segment(s)")
    if not gaps:
        print("  no dropped gaps" + ("" if src_dur else " (pass --source-duration for the trailing gap)"))
        return 0
    dropped = sum(g["duration"] for g in gaps)
    print(f"dropped {format_timestamp(dropped)} across {len(gaps)} gap(s):")
    for g in gaps:
        print(f"  {format_timestamp(g['start'])}–{format_timestamp(g['end'])}  ({g['duration']:g}s)")
    if not src_dur:
        print("  (trailing gap omitted — pass --source-duration to include it)")
    return 0


def cmd_version(_: argparse.Namespace) -> int:
    print(__version__)
    return 0


def _add_source_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--keep", action="append", metavar="IN-OUT[=label]",
                   help="a keep-segment (repeatable), e.g. 0:05-0:12=intro")
    p.add_argument("--file", help="cut-list file: 'START END [label]' per line")
    p.add_argument("--source-duration", help="source length (for the trailing gap)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cutlist", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command")

    pl = sub.add_parser("plan", help="Emit an ffmpeg cut command + timeline")
    _add_source_args(pl)
    pl.add_argument("--input", default="in.mp4", help="source video path")
    pl.add_argument("--output", default="out.mp4", help="output video path")
    pl.add_argument("--mode", choices=("filter", "concat"), default="filter",
                    help="filter=re-encode frame-accurate; concat=stream-copy keyframe-accurate")
    pl.add_argument("--reencode", action="store_true",
                    help="concat mode: re-encode parts instead of stream-copy")
    pl.add_argument("--no-audio", action="store_true", help="filter mode: video only")
    pl.add_argument("--format", choices=("ffmpeg", "json", "summary"), default="ffmpeg")
    pl.set_defaults(func=cmd_plan)

    gp = sub.add_parser("gaps", help="Report kept vs dropped source ranges")
    _add_source_args(gp)
    gp.add_argument("--format", choices=("text", "json"), default="text")
    gp.set_defaults(func=cmd_gaps)

    sub.add_parser("version", help="Print version").set_defaults(func=cmd_version)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
