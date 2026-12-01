# USS-DBS serial protocol

The balance only talks. In continuous output mode it sends one 14-byte ASCII frame per reading, about ten
times per second, and it accepts no commands. Everything below was taken from the vendor manual and
checked against recordings of a USS-DBS51 made on 2026-10-14 and 2026-11-30;
[hardware_acceptance.md](hardware_acceptance.md) lists them.

## The device

| Item | Value |
| --- | --- |
| Model family | U.S. Solid USS-DBS51 precision balance; variants -30 / -50 / -100 for 3000 / 5000 / 10000 g, 0.1 g readability, strain gauge, about 1.5 s to stabilise ([product page](https://ussolid.com/products/u-s-solid-precision-balance-digital-lab-scale-3-kg-5-kg-10-kg-x-0-1g-rs232-and-usb-interface-ac-dc-power-ways-html)) |
| Physical link | RS232, 9-pin (RXD 2↔3, TXD 3↔2, GND 5↔5), through an FTDI FT232 USB serial cable (`VID 0x0403`, `PID 0x6001`) |
| Serial settings | 9600 baud, 8 data bits, no parity, 1 stop bit |
| Direction | Output only. The manual documents no command a computer can send. Tare, zero, calibration, unit selection, counting and percent mode are panel-only |
| Output modes | `C5-0` continuous output (about 10 frames/s); `C5-2` key output (one frame per press of the UNIT key) |
| Setting the output mode | Hold COU until `CO-OFF` appears → TARE → select `C5-` → COU until `C5-0` or `C5-2` → TARE |
| Other panel settings | Backlight `CO-OFF` / `C0-1` / `C0-5`; unit lock `C06-1` … `C06-16`; counting with 10/20/50/100/150/200/250/500 pieces; percent mode via UNIT |

## Frame format

```text
raw : b'+     0.0g  \r\n'
hex : 2b 20 20 20 20 20 30 2e 30 67 20 20 0d 0a
rate: 1150 bytes in 8.0 s, about 82 frames, about 10 frames/s
```

| Position | Bytes | Content | Observed |
| --- | --- | --- | --- |
| 1 | 1 | sign, `+` or `-` | `+`, `-` |
| 2 | 1 | space | ` ` |
| 3–9 | 7 | value, right-aligned, space-padded, with a decimal point | `0.0`, `40.6`, `203.0`, `1.432` |
| 10–12 | 3 | unit code, left-aligned, space-padded | `g`, `T`, `ct`, `PKT` |
| 13 | 1 | CR (`0x0D`) | `\r` |
| 14 | 1 | LF (`0x0A`) | `\n` |

What follows for the connector:

- The frame carries **no stability flag**, so stability is derived in software from the stream.
- There is **no request and response**: the decoder is fed from `data_received` and never sends anything.
- A capture can start mid-frame (1150 bytes is not a multiple of 14), so the decoder resynchronises on the
  `\r\n` terminator and accepts arbitrary chunking.
- The output mode cannot be detected on the wire; it is configured.
- Negative values keep the layout, with `-` in position 1: `b"-    40.6g  \r\n"`.
- Noise can arrive while the port opens (13 bytes once, ending in `\r\n`); the decoder discards it, as it
  discards any segment of the wrong length.
- Nothing is sent while the balance is off or starting up, and the first frame after power-on is complete. The
  USB adapter stays connected, so a switched-off balance shows as silence, not as a lost port.
- Removing the pan gives an ordinary negative weight, not an underload.

## Units

The unit field selects how a value is interpreted. Mass units with a known factor are converted to gram;
`TAR`, `PKT`, `TMR` and `gsm` have no known factor and are reported as unsupported. `%` and `PCS` mean the
balance is in percent or counting mode.

| Code | Unit | Gram per unit |
| --- | --- | --- |
| `g` | gram | 1 |
| `kg` | kilogram | 1000 |
| `ct` | carat | 0.2 |
| `T` | tola | 11.6638038 |
| `dr` | dram | 1.7718451953125 |
| `GN` | grain | 0.06479891 |
| `tlJ` | tael (Japan) | 37.5 |
| `mo` | momme | 3.75 |
| `dwt` | pennyweight | 1.55517384 |
| `oz` | ounce | 28.349523125 |
| `lb` | pound | 453.59237 |
| `tlT` | tael (Taiwan) | 37.5 |
| `ozt` | troy ounce | 31.1034768 |
| `tlH` | tael (Hong Kong) | 37.799364167 |
| `TAR`, `PKT`, `TMR`, `gsm` | mass, factor unknown | — |
| `%` | percent of the reference weight | — |
| `PCS` | pieces (counting mode) | — |

`g`, `T`, `ct` and `PKT` have been captured from a real balance; the other codes come from the manual.
On the tested USS-DBS51, `PKT` carries the gram value, and the oz and lb displays are sent with the code `ct`,
so the connector reads them as carat. At a unit switch the balance can send one frame with the decimal point
in the wrong place, under the old code. See [hardware_acceptance.md](hardware_acceptance.md) for the details
and for what is still open.
