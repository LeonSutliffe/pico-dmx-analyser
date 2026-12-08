# Branding

Working name: **Breakline** (not adopted yet; nothing in the app or repo is renamed).
Tagline: *Every break, every slot, every reply.* Descriptor: *DMX512 · RDM analyser*.

The mark is a DMX packet start (idle, the long break, the mark after break, the start code) shown as the pair DMX really sends: Data+ on top and its mirror, Data−, below.

| File | Use |
|---|---|
| `mark.svg` | Full-colour mark, 32 px and up |
| `mark-small.svg` | Full-colour mark for 16-24 px (fewer, wider steps) |
| `mark-mono.svg` | One-colour trace, `currentColor` (engraving, stickers) |
| `lockup-light.svg`, `lockup-dark.svg` | Mark + name + descriptor for light / dark grounds |
| `icon.ico` | Windows icon, 16-256 px (16-32 px from `mark-small.svg`) |
| `icon-256.png` | Same as PNG |
| `label.svg` | 70 x 24 mm enclosure label, print at 100% |

Colours: Ink `#111827`, Trace cyan `#22D3EE`, Deep cyan `#0891B2` (on light), Signal magenta `#E879F9` (Data− trace), Deep magenta `#C026D3` (on light), Paper `#F8FAFC`, Slate `#475569`, Mist `#94A3B8`.
Cyan and magenta are never status colours; the app keeps red / amber / blue for error / warning / info.

Type: Inter (names, headings, text), JetBrains Mono (timings and hex in docs). Both OFL. The lockups and label use SVG text with Inter, falling back to Segoe UI / Arial.

Where it would go once a name is chosen:
- App and taskbar icon: copy `icon.ico` to `pc/dmxanalyser/icon.ico` (`app.py` already loads it if present).
- Exe icon: `icon='../branding/icon.ico'` in `pc/DMXAnalyser.spec` (currently `icon=None`).
- README header: `<picture>` with `lockup-dark.svg` for dark theme, `lockup-light.svg` otherwise.
