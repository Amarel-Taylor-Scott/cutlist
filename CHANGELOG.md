# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-06-24

### Added
- Declarative cut-list model: `Segment` (source `[start, end)` + label), parsed
  from inline `--keep IN-OUT[=label]` or a `START END [label]` cut-list file.
- Timestamp parsing/formatting for `SS`, `MM:SS`, `HH:MM:SS` (with `.mmm`).
- Timeline (output placement of each kept segment), kept-union merging, overlap
  detection, and dropped-gaps (complement of the kept union, with optional
  trailing gap from `--source-duration`).
- Two ffmpeg emitters: frame-accurate `filter_complex` (trim + concat, re-encode)
  and a stream-copy extract-then-concat-demuxer plan.
- `cutlist` CLI (plan/gaps/version) with ffmpeg/json/summary output. Pure stdlib.
  23 offline tests + CI.
