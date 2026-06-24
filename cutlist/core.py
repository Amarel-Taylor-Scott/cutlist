"""Declarative video cut-list planning — deterministic, pure-stdlib core.

A *cut-list* is an ordered set of keep-segments — each an in/out timestamp pair —
carved out of one source video. This module turns that list into:

  - a **timeline** (where each kept segment lands in the output),
  - the **dropped gaps** (the source ranges that fall on the cutting-room floor),
  - and a ready **ffmpeg** command — either a single frame-accurate
    `filter_complex` (trim + concat, re-encode) or a stream-copy
    extract-then-concat-demuxer script.

Timestamps accept `SS(.mmm)`, `MM:SS(.mmm)`, or `HH:MM:SS(.mmm)`, or plain
seconds. Everything here is pure derivation from the inputs — no pixels, no
network, no probing of the source. Only the final render needs ffmpeg.
"""

from __future__ import annotations

from dataclasses import dataclass, field

_EPS = 1e-9

# ---- timestamps -----------------------------------------------------------

def parse_timestamp(s: str | float | int) -> float:
    """Parse a timestamp into seconds.

    Accepts ``"90"``, ``"90.5"``, ``"1:30"``, ``"1:30.5"``, ``"01:02:03"``,
    ``"01:02:03.250"``, or a number. Raises ``ValueError`` on anything else.
    """
    if isinstance(s, (int, float)):
        sec = float(s)
        if sec < 0:
            raise ValueError(f"timestamp must be >= 0, got {s}")
        return sec
    text = str(s).strip()
    if not text:
        raise ValueError("empty timestamp")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"bad timestamp {s!r}: too many ':' groups")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"bad timestamp {s!r}: non-numeric component") from None
    if any(n < 0 for n in nums):
        raise ValueError(f"bad timestamp {s!r}: negative component")
    # right-aligned: [..., hours, minutes, seconds]
    factors = [1.0, 60.0, 3600.0]
    sec = 0.0
    for value, factor in zip(reversed(nums), factors):
        sec += value * factor
    return sec


def format_timestamp(seconds: float) -> str:
    """Seconds → ``HH:MM:SS.mmm`` (millisecond precision)."""
    if seconds < -_EPS:
        raise ValueError(f"cannot format negative time {seconds}")
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds - h * 3600 - m * 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def _g(v: float) -> str:
    """Compact numeric string for an ffmpeg argument (no trailing zeros)."""
    return f"{round(float(v), 6):g}"

# ---- segments -------------------------------------------------------------

@dataclass(frozen=True)
class Segment:
    """A keep-segment: source ``[start, end)`` in seconds, with an optional label."""

    start: float
    end: float
    label: str = ""

    @property
    def duration(self) -> float:
        return self.end - self.start

    def validated(self) -> "Segment":
        if self.start < -_EPS or self.end < -_EPS:
            raise ValueError(f"segment times must be >= 0, got ({self.start}, {self.end})")
        if self.end <= self.start + _EPS:
            raise ValueError(f"segment end ({self.end}) must be > start ({self.start})")
        return self


def parse_keep(spec: str) -> Segment:
    """Parse an inline ``IN-OUT`` (optionally ``IN-OUT=label``) keep spec.

    Examples: ``"0:05-0:12"``, ``"00:01:30-00:01:45=chorus"``.
    """
    text = spec.strip()
    label = ""
    if "=" in text:
        text, label = text.split("=", 1)
        label = label.strip()
    if "-" not in text:
        raise ValueError(f"keep spec must be IN-OUT, got {spec!r}")
    in_s, out_s = text.split("-", 1)
    return Segment(parse_timestamp(in_s), parse_timestamp(out_s), label).validated()


def parse_cutlist_text(text: str) -> list[Segment]:
    """Parse a cut-list file: one ``START END [label...]`` per line.

    Blank lines and ``#`` comments are ignored. ``START``/``END`` are timestamps;
    the optional label is the remainder of the line (may contain spaces).
    """
    segs: list[Segment] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            raise ValueError(f"line {lineno}: expected 'START END [label]', got {raw!r}")
        start = parse_timestamp(parts[0])
        end = parse_timestamp(parts[1])
        label = parts[2].strip() if len(parts) == 3 else ""
        segs.append(Segment(start, end, label).validated())
    return segs

# ---- analysis -------------------------------------------------------------

def total_duration(segments: list[Segment]) -> float:
    """Total output duration = sum of kept-segment durations (counts overlaps twice)."""
    return sum(s.validated().duration for s in segments)


def timeline(segments: list[Segment]) -> list[dict]:
    """Per-segment placement in the concatenated output, in list order."""
    out: list[dict] = []
    pos = 0.0
    for i, seg in enumerate(segments):
        s = seg.validated()
        d = s.duration
        out.append({
            "i": i,
            "label": s.label,
            "in": round(s.start, 6),
            "out": round(s.end, 6),
            "in_ts": format_timestamp(s.start),
            "out_ts": format_timestamp(s.end),
            "duration": round(d, 6),
            "out_start": round(pos, 6),
            "out_end": round(pos + d, 6),
        })
        pos += d
    return out


def kept_union(segments: list[Segment]) -> list[tuple[float, float]]:
    """Merge kept segments into a sorted union of non-overlapping source intervals."""
    intervals = sorted((s.validated().start, s.end) for s in segments)
    merged: list[tuple[float, float]] = []
    for a, b in intervals:
        if merged and a <= merged[-1][1] + _EPS:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def overlaps(segments: list[Segment]) -> list[tuple[int, int]]:
    """Index pairs ``(i, j)`` whose source ranges overlap (touching is not overlap)."""
    segs = [s.validated() for s in segments]
    hits: list[tuple[int, int]] = []
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            if segs[i].start < segs[j].end - _EPS and segs[j].start < segs[i].end - _EPS:
                hits.append((i, j))
    return hits


def dropped_gaps(segments: list[Segment], source_duration: float | None = None) -> list[dict]:
    """Source ranges that are dropped (the complement of the kept union).

    Leading and interior gaps are always reported; the trailing gap (after the
    last kept segment) only when ``source_duration`` is known.
    """
    gaps: list[dict] = []
    prev = 0.0
    for a, b in kept_union(segments):
        if a - prev > _EPS:
            gaps.append({"start": round(prev, 6), "end": round(a, 6),
                         "duration": round(a - prev, 6)})
        prev = b
    if source_duration is not None and source_duration - prev > _EPS:
        gaps.append({"start": round(prev, 6), "end": round(source_duration, 6),
                     "duration": round(source_duration - prev, 6)})
    return gaps

# ---- ffmpeg emitters ------------------------------------------------------

def ffmpeg_filter_complex(
    segments: list[Segment],
    input_path: str = "in.mp4",
    output_path: str = "out.mp4",
    *,
    audio: bool = True,
) -> str:
    """A single frame-accurate ffmpeg command (trim + concat, re-encodes).

    Each segment becomes a ``trim``/``atrim`` chain reset to zero PTS; all are
    joined with the ``concat`` filter. Frame/sample-accurate regardless of
    keyframe placement, at the cost of a re-encode.
    """
    segs = [s.validated() for s in segments]
    if not segs:
        raise ValueError("need at least one segment")
    parts: list[str] = []
    labels: list[str] = []
    for i, s in enumerate(segs):
        a, b = _g(s.start), _g(s.end)
        parts.append(f"[0:v]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{i}]")
        if audio:
            parts.append(f"[0:a]atrim=start={a}:end={b},asetpts=PTS-STARTPTS[a{i}]")
        labels.append(f"[v{i}][a{i}]" if audio else f"[v{i}]")
    n = len(segs)
    if audio:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=1[outv][outa]")
        maps = '-map "[outv]" -map "[outa]"'
    else:
        parts.append("".join(labels) + f"concat=n={n}:v=1:a=0[outv]")
        maps = '-map "[outv]"'
    fc = ";".join(parts)
    return f'ffmpeg -i {input_path} -filter_complex "{fc}" {maps} {output_path}'


def ffmpeg_concat(
    segments: list[Segment],
    input_path: str = "in.mp4",
    output_path: str = "out.mp4",
    *,
    copy: bool = True,
    part_prefix: str = "part",
    list_file: str = "concat.txt",
) -> dict:
    """Extract-then-concat-demuxer plan (can stream-copy; keyframe-accurate).

    Returns a structured plan: per-segment extraction commands, the concat
    list-file content, and the final concat command. With ``copy=True`` the
    cuts snap to the nearest keyframe (fast, no re-encode).
    """
    segs = [s.validated() for s in segments]
    if not segs:
        raise ValueError("need at least one segment")
    codec = "-c copy" if copy else "-c:v libx264 -c:a aac"
    extract: list[str] = []
    parts: list[str] = []
    for i, s in enumerate(segs):
        part = f"{part_prefix}{i:03d}.mp4"
        parts.append(part)
        extract.append(
            f"ffmpeg -y -ss {_g(s.start)} -to {_g(s.end)} -i {input_path} {codec} {part}"
        )
    list_content = "\n".join(f"file '{p}'" for p in parts)
    concat_cmd = f"ffmpeg -y -f concat -safe 0 -i {list_file} -c copy {output_path}"
    return {
        "copy": copy,
        "extract": extract,
        "list_file": list_file,
        "list_content": list_content,
        "concat": concat_cmd,
    }
