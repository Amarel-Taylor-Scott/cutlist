# Security Policy

`cutlist` parses cut-list text and timestamps locally and emits ffmpeg command
strings. It makes no network calls and never executes ffmpeg itself.

- The emitted commands embed the input/output paths you pass. Treat generated
  commands as you would any shell command — review before running, and avoid
  passing untrusted paths straight into a shell.

## Reporting

Email **amarel.taylor.s@gmail.com** for any security concern rather than opening a
public issue.
