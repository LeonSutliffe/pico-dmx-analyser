<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/lockup-dark.svg">
    <img src="branding/lockup-light.svg" alt="Advanced DMX Analyser" width="410">
  </picture>
</p>

# Advanced DMX Analyser

USB DMX512 / RDM analyser built on a Waveshare RP2350-Zero, plus a portable Windows app.

- `firmware/` – Arduino-IDE sketch for the RP2350-Zero (arduino-pico core)
- `pc/` – Windows desktop app (Python + Qt), built to a single portable `DMXAnalyser.exe`
- `protocol/USB_PROTOCOL.md` – the USB protocol shared by both
- `hardware/` – schematic, stripboard layout and BOM
- `branding/` – logo, icon and enclosure label

## Getting the app
Every push builds `DMXAnalyser.exe` on GitHub Actions. Open the **Actions** tab, pick the
latest "Build Windows app" run, and download the `DMXAnalyser-windows` artifact. No install
needed: unzip and run. Tagged releases (`v*`) attach the exe to a GitHub Release.
