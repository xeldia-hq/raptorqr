# raptorqr

[![PyPI](https://img.shields.io/pypi/v/raptorqr.svg)](https://pypi.org/project/raptorqr/)
[![Python versions](https://img.shields.io/pypi/pyversions/raptorqr.svg)](https://pypi.org/project/raptorqr/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/xeldia-hq/raptorqr/blob/main/LICENSE)
[![CI](https://github.com/xeldia-hq/raptorqr/actions/workflows/ci.yml/badge.svg)](https://github.com/xeldia-hq/raptorqr/actions/workflows/ci.yml)

Wire-compatible Python library and terminal CLI for **RaptorQR** animated-QR
file transfer: encode a file or text into a looping stream of QR codes, scan it
with a camera on another device, and reconstruct the original bytes.

`raptorqr` is a Python port of the [`@raptorqr/core`](https://www.npmjs.com/package/@raptorqr/core)
and [`@raptorqr/cli`](https://www.npmjs.com/package/@raptorqr/cli) packages. The
transport format is byte-for-byte compatible with upstream, so Python and Node
senders/receivers can be mixed in either direction.

## Features

- **RaptorQ fountain-code FEC** (RFC 6330) via the `raptorq` PyPI wheel
- **CRC-32C** packet integrity (Castagnoli, via `google-crc32c`)
- **Raw DEFLATE** compression with the upstream threshold/flag heuristics
- **Filename/MIME metadata envelope** for file transfers
- **Byte-mode QR matrices** via `segno` (binary-safe, high bytes preserved)
- **Flicker-free terminal player** with pause, FPS controls and a status bar
- **Animated GIF export** and optional **QR decoding** back to files
- **Playback strategies**: `fast-start`, `balanced`, `even-spread`

## Installation

Run the CLI without installing anything:

```bash
uvx raptorqr --help
```

Or, if the package is importable (for example, installed in the current
environment), run it as a module:

```bash
python -m raptorqr --help
```

Install the CLI in an isolated environment:

```bash
pipx install raptorqr
```

Install as a library (or into the current environment):

```bash
pip install raptorqr

# optional extras
pip install 'raptorqr[gif]'      # animated GIF export (Pillow)
pip install 'raptorqr[decode]'   # QR decoding (zxing-cpp + Pillow)
pip install 'raptorqr[dev]'      # tests, lint, typing
```

Python 3.10 or newer is required.

## CLI

Send a file (the filename and MIME type are preserved in the stream):

```bash
raptorqr document.pdf
```

Send text from stdin:

```bash
cat secret.txt | raptorqr
echo "Hello, world!" | raptorqr
```

With no file argument, the CLI reads from stdin; press Ctrl-D (EOF) to finish input.

Tune the QR profile and playback:

```bash
raptorqr -f 20 -q 24 -e L -o balanced document.pdf
raptorqr -r -i -m text/plain -n note.txt document.txt
```

Export an animated GIF instead of playing:

```bash
raptorqr -g stream.gif document.pdf
```

Decode a GIF, a single QR image, or a directory of QR frame images back into a
file (requires the optional `decode` extra: `pip install 'raptorqr[decode]'`):

```bash
raptorqr decode stream.gif -o document.pdf
raptorqr decode frame.png -o document.pdf
raptorqr decode frames/ -o document.pdf
raptorqr decode stream.gif -s
```

During playback, the footer shows status, progress, active settings, and live
controls:

- `Space`: pause / resume
- `+` / `-`: increase / decrease FPS (`1`–`60`)
- `,` / `.` (or `<` / `>`): decrease / increase QR version by `1`
- `[` / `]`: decrease / increase QR version by `5` (clamped to terminal size)
- `e`: cycle QR error correction (`L` → `M` → `Q` → `H`)
- `o`: cycle frame order (`fast` → `balanced` → `spread`)
- `r`: toggle raw / DEFLATE compression
- `i`: toggle light-on-dark invert mode
- `q` / `Ctrl-C`: quit

The player uses the alternate screen buffer and always restores the terminal.

### Flags

When `-f`, `-q`, or `-o` are omitted, `raptorqr` auto-tunes them based on the
preprocessed payload size, source frame count, and terminal viewport:

- **QR version (`-q`)**: smallest version that fits a single frame for tiny
  payloads; otherwise the largest version that fits the terminal (capped at
  `V30`). Explicit `-q` values silently shrink to fit the terminal.
- **FPS (`-f`)**: `1` frame → `2`, `2–5` → `8`, `6–20` → `12`, `21–60` → `15`,
  `>60` → `20`.
- **Order (`-o`)**: `≤10` source frames → `fast`, `11–50` → `balanced`,
  `>50` → `spread`.

| Flag | Default | Options / Notes |
| --- | --- | --- |
| `-f`, `--fps N` | `auto` | Playback speed in frames per second (`1`–`60`) |
| `-q`, `--qr-version V` | `auto` | QR density/version (`1`–`40`); silently shrinks to fit terminal |
| `-e`, `--ecc LEVEL` | `L` | QR error correction: `L` (fastest), `M`, `Q`, `H` (most resilient) |
| `-o`, `--order MODE` | `auto` | Frame order: `fast` (source-first), `balanced`, `spread` (interleaved) |
| `-r`, `--raw` | off | Send raw bytes without DEFLATE compression |
| `-i`, `--invert` | off | Render light-on-dark for light terminal themes |
| `-n`, `--name NAME` | input name | Override the filename metadata sent in the stream |
| `-m`, `--mime TYPE` | auto | Override MIME type (e.g. `text/plain`, `application/json`, `application/pdf`, `image/png`, `application/octet-stream`; any valid MIME type is accepted) |
| `-g`, `--gif PATH` | — | Export an animated GIF instead of playing in the terminal |
| `-V`, `--version` | — | Print the `raptorqr` version and exit |

### `decode` flags

Requires `pip install 'raptorqr[decode]'` (`zxing-cpp` + `Pillow`).

| Flag | Meaning |
| --- | --- |
| `-o`, `--output PATH` | Write the decoded file to `PATH` (default: transmitted filename or `recovered.bin`) |
| `-s`, `--stdout` | Write decoded bytes to stdout instead of a file |

## Library API

```python
from raptorqr import Decoder, packetize

# Encode: returns transport frames and playback index metadata.
result = packetize(
    b"hello over QR",
    is_text=True,
    compress=True,
    max_transport_payload_size=201,  # V10-M
    repair_percent=10,
)
for frame in result.frames:
    ...  # render each frame as a QR code

# Decode: stateful; tolerates loss, duplicates and out-of-order frames.
decoder = Decoder()
for frame in result.frames:
    decoded = decoder.push(frame)
    if decoded is not None:
        print(decoded.text)
        break
```

QR matrices and playback order:

```python
from raptorqr import create_playback_orders, encode_qr_matrix, max_byte_capacity

capacity = max_byte_capacity(10, "M")  # 213 bytes for V10-M
matrix = encode_qr_matrix(result.frames[0], 10, "M")  # list[list[bool]]
orders = create_playback_orders(
    result.source_packet_indices,
    result.repair_packet_indices,
    "balanced",
)
print(orders.initial_order, orders.loop_order)
```

Animated GIF export:

```python
from raptorqr.gif import create_qr_gif

matrices = [encode_qr_matrix(frame, 10, "M") for frame in result.frames]
create_qr_gif(matrices, "stream.gif", delay_ms=100, scale=4)
```

QR decoding:

```python
from raptorqr.decode import decode_source

decoded = decode_source("stream.gif")
# filename and mime_type are None for text transfers
print(decoded.filename, decoded.mime_type, len(decoded.data))
```

## Protocol compatibility

The transport is profile-agnostic: every frame carries the same 8-byte header
(magic `0x51`, little-endian packed word, 24-bit data length), the FEC payload,
and a little-endian CRC-32C trailer. Receivers infer the QR profile from the
decoded payload length.

| raptorqr (Python) | `@raptorqr/core` | Transport | FEC codec | Notes |
| --- | --- | --- | --- | --- |
| `0.2.x` | `0.1.x` | v1, 8-byte header + CRC-32C | RaptorQ (`symbolIndex = 31`) | Auto-tuning CLI, live controls; deprecated `js-rlnc` detected but not decoded |
| `0.1.x` | `0.1.x` | v1, 8-byte header + CRC-32C | RaptorQ (`symbolIndex = 31`) | Deprecated `js-rlnc` packets are detected but not decoded |

The modern RaptorQ path is the only FEC codec implemented. The deprecated JS
RLNC path and the `--serve` web preview server from upstream are intentionally
out of scope.

## Development

```bash
uv venv
uv pip install -e '.[dev]'
pytest
ruff check .
mypy src
```

Golden interop fixtures live in `tests/fixtures/` and are verified against
[`infrost/RaptorQR`](https://github.com/infrost/RaptorQR). See the wire-format
reference in
[`SPEC.md`](https://github.com/xeldia-hq/raptorqr/blob/main/SPEC.md).

## Credits and license

MIT licensed. Source and issue tracker:
**[xeldia-hq/raptorqr](https://github.com/xeldia-hq/raptorqr)**.

Protocol design and the reference implementation: **[infrost/RaptorQR](https://github.com/infrost/RaptorQR)**
(upstream `@raptorqr/core` and `@raptorqr/cli`). This project is an independent
Python port and is not affiliated with the upstream maintainers.

RaptorQ is implemented by [`cberner/raptorq`](https://github.com/cberner/raptorq);
QR encoding uses [`segno`](https://github.com/heuer/segno); CRC-32C uses
[`google-crc32c`](https://github.com/googleapis/python-crc32c).
