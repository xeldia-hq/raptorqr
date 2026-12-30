# Changelog

## 0.2.0

### Highlights

- **Smart auto-tuning**: When `-q`, `-f`, or `-o` are omitted, `raptorqr`
  automatically selects the QR version, FPS, and frame order based on the
  preprocessed payload size, source frame count, and terminal viewport.
  - Small single-frame payloads pick the smallest QR version for fast scanning;
    larger payloads scale up to the largest terminal-fitting version (capped at
    `V30`).
  - Explicit `-q` values silently clamp to fit the terminal with no stderr
    warning.
  - FPS scales conservatively with source frame count (`1→2`, `2–5→8`,
    `6–20→12`, `21–60→15`, `>60→20`).
  - Frame order scales with source frame count (`≤10→fast`, `11–50→balanced`,
    `>50→spread`).
- **Live playback controls**: Adjust QR version (`,`/`.`, `<`/`>` for `±1`,
  `[`/`]` for `±5`), FPS (`+`/`-`), ECC (`e`), frame order (`o`), raw/DEFLATE
  compression (`r`), and invert mode (`i`) live while flashing.
- **Footer scaling & cleanup fixes**: Re-reads terminal size on every redraw,
  leaves a 1-column right margin to prevent auto-wrapping, compacts the status
  line cleanly on narrow terminals, and clears below the footer (`\x1b[J`) to
  prevent leftover ghost lines.

### Breaking CLI Changes

- `-V` / `--version` now prints the `raptorqr` version (was `--app-version`).
- `-q` / `--qr-version` sets the QR version (was `--version`).
- `-o` / `--order {fast,balanced,spread}` sets frame order (was `--strategy`).
- `-r` / `--raw` disables DEFLATE compression (was `--no-compress`).
- `-n` / `--name` overrides filename metadata (was `--filename`).
- Added short flags for all options (`-f`, `-q`, `-e`, `-o`, `-r`, `-i`, `-n`,
  `-m`, `-g`, `-V`, and `-s` on `decode`).
- Default ECC changed from `M` to `L` for higher throughput on screen-to-camera
  links.

## 0.1.0

- Initial wire-compatible Python port of `@raptorqr/core` and `@raptorqr/cli`.
