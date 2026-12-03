# Hardware (rev K)

Stripboard build: Waveshare RP2350-Zero + MAX3485 module + ADS1015 board, no isolation.

- `schematic/DMX_analyser_schematic.html` – schematic, stripboard views and notes in one page (open in a browser)
- `schematic/DMX_analyser_schematic.svg` – schematic on its own
- `stripboard/sb_parts.svg`, `sb_copper.svg` – stripboard component side and copper side (cuts)
- `stripboard/layout.py` – the 32x24 stripboard layout as data
- `stripboard/check.py` – connectivity checker (`python3 check.py`, run in this folder)
- `stripboard/render.py` – regenerates the two stripboard SVGs from `layout.py`
- `bom/DMX_analyser_BOM.xlsx`, `bom/DMX_analyser_BOM_v1.csv` – bill of materials (prices unverified)
- `LOGIC_PROBE.md` – two-channel logic probe inputs (GP2, GP15) on fly leads, with input protection; the stripboard is unchanged
