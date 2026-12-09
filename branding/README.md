# Branding

Name: **Advanced DMX Analyser** (Leon, 2026-12-09). Descriptor: *DMX512 · RDM · USB*. Tagline (optional): *Every break, every slot, every reply.*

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

Where it is used:
- App window and taskbar icon: `pc/dmxanalyser/icon.ico` (a copy of `icon.ico`; re-copy if the icon changes), loaded by `app.py`.
- Exe icon and bundled window icon: `pc/DMXAnalyser.spec`.
- Window title and app name: `app.py`.
- Repo README header: `<picture>` with `lockup-dark.svg` / `lockup-light.svg`.
- Enclosure: `label.svg` (70 x 24 mm, print at 100%).

The exe and firmware file names (`DMXAnalyser.exe`, `DMXAnalyser.uf2`) are unchanged so the build, releases and firmware updater keep working.
