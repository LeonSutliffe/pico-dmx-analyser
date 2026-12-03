# Logic probe inputs (firmware 0.5+)

Two extra inputs that turn the analyser into a small two-channel logic analyser,
for signals the MAX3485 can't read: TTL UARTs inside fixtures, PWM, single-ended
3.3 V or 5 V logic. They are plain fly leads from the RP2350-Zero. **The rev K
stripboard is not changed**: no new parts on it, no new cuts, no moved links.

| channel | Pico pin | where on the RP2350-Zero | stripboard hole |
|---|---|---|---|
| CH1 | GP2 | right header, 3rd pin from the USB end | D10 |
| CH2 | GP15 | left header, 8th pin from the USB end | I4 |
| ground | GND | left header, 2nd pin from the USB end | C4 |

Both pins are free on rev K, and their strip segments carry nothing else (D8–D10
is cut off at D7 and D11, I1–I6 at I7). Both are 5 V tolerant pins on the RP2350
(only the ADC pins GP26–GP29 are not).

## Wiring

1. Solder a fly lead to the top of each of the three header pins where it comes
   through the RP2350-Zero (GP2, GP15, GND). Keep the joints small so they don't
   bridge to the next pin.
2. Put the input parts **in line in the leads**, at the probe end, under heatshrink.
   Use one of these per channel:

| target signal | parts per channel (from stock) | what the pin sees |
|---|---|---|
| 3.3 V logic | **470 Ω** in series | the signal, current limited if something goes wrong |
| 5 V logic | **10 kΩ** in series, then **20 kΩ** from the pin side to the ground lead | 5 V becomes 3.33 V |

```
3.3 V:  target ──[470R]────────────── GP2 / GP15

5 V:    target ──[10k]──┬──────────── GP2 / GP15
                        └─[20k]──┐
        target GND ──────────────┴─── GND
```

Why the divider for 5 V, when the pins are 5 V tolerant: they only tolerate 5 V
while the Pico is powered. If the target is on and the analyser's USB is
unplugged, 5 V straight onto the pin is out of spec. The divider keeps the pin at
3.3 V either way, so no clamp diode is needed. Don't use the 5 V divider on a
3.3 V signal: it would only reach 2.2 V, too close to the input threshold.

The 470 Ω has no effect on speed. The 10k/20k divider plus the pin's own
capacitance gives about 70 ns rise time, fine up to roughly 1–2 MHz.

3. Getting the leads out of the box: the enclosure only has the two XLRs and the
   USB-C, so run the three leads out beside the USB cable, or add a small hole
   with a grommet if you want them permanently. A 3-way Dupont plug on the end
   (CH1, CH2, GND) makes swapping between the 3.3 V and 5 V leads easy.

## Using it

Analysis > Logic in the PC app: tick CH1 and/or CH2. The two channels and the
DMX receiver's raw edges (toolbar *Raw edges*) share one time axis, so you can
see the probe next to the DMX data. The table under the trace gives level,
edges, frequency, duty, shortest high/low pulse and a bit rate guess.

- Internal pull-up (about 50 kΩ) is on by default, so an unconnected input sits
  high and quiet. Pull-down is offered but is unreliable on early RP2350 chips
  (erratum E9), so prefer pull-up or no pull.
- Resolution 13 ns (2 clocks at 150 MHz). Pulses shorter than about 30 ns can be
  missed.
- Continuous streaming is limited by USB to roughly 200,000 edges a second over
  both channels. A UART at 250 kbit/s or slower, PWM and most control signals fit;
  an SPI clock at several MHz doesn't, and the app warns when runs are dropped.

## Safety

- **Not isolated.** The probe ground is the analyser's ground, which is the PC's
  USB ground and XLR pin 1. Only probe equipment that is happy to share a ground
  with your laptop.
- Logic levels only (0–5 V). Not for 12/24 V signals, RS-485/DMX lines (use the
  XLR input) or anything mains referenced.
