# Echo-S3 Custom Board

![echo-s3 top](render-top.png)

This is the custom board I use in the robot heads. It's everything from the Atom Echo version baked into one board: an ESP32-S3 (16MB flash, 8MB PSRAM), an I2S mic, a 3W speaker amp, four servo headers, a Qwiic port and a 16-pin GPIO breakout, all powered and programmed over one USB-C. It's a 64 × 53 mm, 2-layer board.

I've had mine made, and they work, but treat this as a hobby board, not a product. You order it at your own risk.

## What's in here

- `echo-s3_gerbers.zip`: the board itself. Upload this to any fab (I've used PCBWay and the files are set up for JLCPCB).
- `echo-s3_bom.csv` and `echo-s3_cpl.csv`: parts list and placement files for JLCPCB assembly (top side only).

## Ordering

1. Upload `echo-s3_gerbers.zip` at [JLCPCB](https://jlcpcb.com) or [PCBWay](https://www.pcbway.com). The defaults are fine: 2 layers, 1.6 mm, any colour.
2. If you want it assembled, turn on PCB Assembly (top side) and upload the BOM and CPL files (*JLCPCB format)
   1. Check every BOM line is in stock, and swap in a same-value, same-package part if not
   2. Check the rotation of the chips, the LED and the diode in the placement preview before paying. A rotated part is the easiest way to get a dead board.
3. Solder the through-hole bits yourself: a JST-PH 2-pin for the speaker (J2), 1×3 headers for the servos (J4–J7), and a 1×16 header for the GPIO breakout (J8).

## Pins

| Function | GPIO |
| --- | --- |
| Jaw servo (J4) | 10 |
| Eye servo (J5) | 11 |
| Spare servos (J6, J7) | 12, 13 |
| Amp BCLK / LRCLK / DIN | 5 / 6 / 7 |
| Amp enable | 8 |
| Mic SCK / WS / SD | 41 / 42 / 40 |
| Qwiic SDA / SCL | 1 / 2 |
| RGB LED | 48 |

The mic is bottom-ported, so sound reaches it through the small hole from the back of the board. Face the back towards your case opening (or leave an air gap behind it).

If you'd rather just buy one from me, there's an [interest form](https://docs.google.com/forms/d/e/1FAIpQLSf1oQISc4A6ok8PYgnak2ydWfCsZbL1rQXrDIhA1WcpGZMKwQ/viewform).

## License

The board files in this folder are licensed under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). You're welcome to build, share and remix it for non-commercial use (with credit). If you want to sell boards or products built on it, get in touch first.
