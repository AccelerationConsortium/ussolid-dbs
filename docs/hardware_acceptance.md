# Hardware acceptance

A balance and adapter combination counts as verified once it has an entry here. Green CI is necessary but
not enough: CI runs the simulation only.

## Verified hardware

| Date | Balance | Capacity | Adapter | Host | Verified |
| --- | --- | --- | --- | --- | --- |
| 2026-10-14 | USS-DBS51 (0.1 g) | unknown (3, 5 or 10 kg) | FTDI FT232 RS232 cable | macOS | `uv run pytest -m hardware` (9 passed; the operator-assisted reconnect test was not run); continuous output `C5-0`; SiLA server against the real balance, see below |
| 2026-11-30 | USS-DBS51 (0.1 g) | unknown | FTDI FT232 RS232 cable | macOS | `./scripts/check.sh`; `uv run pytest -m hardware` with the connector stopped; exclusive port access; SiLA server against the real balance; four recordings, see below |

### SiLA server check, 2026-10-14

The connector was started with `connector start` in simulation mode and checked with the `sila` client
package over gRPC (not the SiLA Browser):

- All five features were listed. The `WeighingService` definition carried the `MinimalInclusive`
  constraint on `SetTareWeight` and the extra errors; the status definition carried the `Set` values and
  the `1/s` unit.
- `GetStableWeight` returned 25.4; `SetTareWeight(-1)` was rejected as a validation error; `TareStable`,
  `SetTareWeight`, `Zero` and `TareWeight` behaved as documented; every status property read the
  simulated state.
- `StartRealMode` switched to the attached USS-DBS51 and `GetStableWeight` returned 0.0 with an empty pan;
  `SetTareWeight(5)` made the net weight −5.0; `StartSimulationMode` switched back.

Not yet done by an operator: place an object, `Tare`, remove it and watch `Weight` go negative. The SiLA
Browser itself was not used.

### Hardware session, 2026-11-30

Checked on the real balance in continuous output (`C5-0`) with the connector from this repository:

- `scripts/read_weight.py` against the running connector showed the weight on the display.
- Software tare and zero through SiLA behaved as documented. Mixed with TARE on the panel, the net weight
  differs from the display, as the README explains; zeroing again with an empty pan lines them up.
- Pulling the adapter out while the connector ran and plugging it back in: the connector reported the loss and
  reconnected by itself.
- A second program on the port (the hardware tests, `scripts/capture_raw.py`) failed within 0.25 s with "in use
  by another program" while the connector ran. With the connector stopped, the hardware tests passed.

Four recordings answer open questions. They are in `tests/io_layer/fixtures/frames/` and replayed by
`tests/io_layer/test_recordings.py`:

| Recording | What was done | What the balance sent |
| --- | --- | --- |
| `unit_cycle_20261130T211451Z` | 40.6 g on the pan; UNIT pressed through every unit and back to g | g, PKT, T, ct, oz, lb in that order; see the table below |
| `negative_value_20261130T213942Z` | 40.6 g on the pan, TARE on the panel, object lifted off | `b"-    40.6g  \r\n"`: the minus sign takes the place of the plus sign, the layout is unchanged; stable at −40.6 g |
| `pan_removed_20261130T215050Z` | empty pan, pan lifted off for about 8 s and put back (saved as `underload`) | an ordinary −198.0 g, the weight of the pan; no underload code |
| `power_on_20261130T215848Z` | balance switched off for about 10 s and on again, adapter plugged in | 13.5 s of silence, then complete `b"+     0.0g  \r\n"` frames; continuous output and grams were kept |

Units with 40.6 g on the pan:

| Display | Frame | The connector reads | Correct |
| --- | --- | --- | --- |
| g | `b"+    40.6g  \r\n"` | 40.6 g | yes |
| PKT | `b"+    40.6PKT\r\n"` | `UnsupportedUnit` | the value is the gram value; the factor is unknown |
| T | `b"+    3.48T  \r\n"` | 40.59 g (tola) | yes |
| ct | `b"+   203.0ct \r\n"` | 40.60 g | yes |
| oz | `b"+   1.432ct \r\n"` | 0.2864 g | **no**: the value is in ounces, the code says carat |
| lb | `b"+   0.089ct \r\n"` | 0.0178 g | **no**: the value is in pounds, the code says carat |

More findings from the recordings:

- At two of the six unit switches one frame carried the new value with the decimal point in the wrong place,
  under the old code: `b"+   20.30T  \r\n"` between T and ct, `b"+   143.2ct \r\n"` between ct and oz. A
  single frame never counts as stable, so `GetStableWeight` does not return it, but `Weight` passes it on once.
  A unit switch causes no gap in the output.
- While the port opened, 13 bytes of noise arrived before the first frame
  (`02 02 02 02 a2 82 72 b2 3a 81 20 0d 0a`). The decoder drops them.
- While the balance is off or starting up, nothing is sent. The adapter is powered over USB and stays
  connected, so the connector sees silence, not a lost port: after 2 s it reports `NoReading` ("stopped
  sending readings"), and half a second after the first frame it streams again without reconnecting.

What follows for users: keep the display on g (T and ct are correct too). Nothing in an oz or lb frame shows
that the code is wrong, so the connector cannot catch it. A removed pan is a valid negative weight to the
connector.

## Open questions

Each answer should become a capture under `tests/io_layer/fixtures/frames/` and a test.

- [ ] Q1: Capacity of the tested unit (3, 5 or 10 kg): label on the balance, or the value shown at TARE-CAL.
- [x] Q2: Negative frame layout (`-` at position 1, value right-aligned?): tare an object, remove it, capture.
  Answered 2026-11-30: yes, `-` takes the place of `+` and the layout is otherwise unchanged
  (`negative_value_20261130T213942Z`).
- [ ] Q3: The exact 3-character code of every unit (`kg`, `ct`, `ozt`, `dwt`, `GN`, `tlH`, …): cycle the UNIT key and capture each.
  Partly answered 2026-11-30: g, PKT, T and ct as documented, oz and lb arrive as `ct` (`unit_cycle_20261130T211451Z`).
  The UNIT key offered only g, PKT, T, ct, oz and lb, so kg and the other codes are still unseen. The 2026-10-14
  recording once named `unit_kg` holds only gram frames and is now `object_placed_20261014T150147Z`.
- [ ] Q4: Percent and counting mode codes (`%`, `PCS`?) and value format: enable both modes and capture.
- [ ] Q5: How overload and underload appear on the wire (dashes, `OL`, silence?): lift the pan for underload; overload only if safe. The connector currently assumes a representation.
  Partly answered 2026-11-30: removing the 198 g pan gives an ordinary −198.0 g, not an underload
  (`pan_removed_20261130T215050Z`). Overload was not tried.
- [ ] Q6: Does output pause during calibration or menu navigation? Capture while pressing TARE-CAL and COU.
- [ ] Q7: Is the key output frame (`C5-2`) identical, with no extra bytes? Switch to `C5-2`, press UNIT, capture.
- [ ] Q8: Does the balance react to any inbound bytes (`T`, `Z`, `P`, `\r\n`)? Exploratory; document the result.
- [x] Q9: Behaviour at power-on and warm-up: do frames start immediately? Power cycle and capture.
  Answered 2026-11-30: nothing is sent while the balance is off or starting; the first frame after power-on is
  a complete reading, and the output mode and unit are kept (`power_on_20261130T215848Z`).
- [ ] Q10: Is the balance's own USB port a separate CDC device (VID/PID) with the same frames? Plug in USB instead of RS232.
- [ ] Q11: Value formatting at 10000.0 g (all 7 characters) and the decimals of the -30 model.
- [ ] Q12: Is the cadence unchanged in counting and percent mode (still about 10 Hz)? Does a unit change produce a gap or a malformed frame?
  Partly answered 2026-11-30: a unit change causes no gap, but can send one frame with a shifted decimal point.
  Counting and percent mode were not recorded yet.
