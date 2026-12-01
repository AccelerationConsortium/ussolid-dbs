# USS-DBS balance connector

A [SiLA 2](https://sila-standard.com/) connector for U.S. Solid USS-DBS series precision balances, built with the
[UniteLabs CDK](https://docs.unitelabs.io/connector-development). The balance only sends: over RS232 it streams
its display value about ten times per second and accepts no commands. The connector turns that stream into
weights, decides in software when a weight is stable, emulates zero and tare, and serves all of it through the
standard UniteLabs `WeighingService`. It runs with or without a balance attached.

Licensed under the [MIT License](LICENSE).

## Start here

You need [uv](https://docs.astral.sh/uv/) 0.13.10 exactly (`uv --version`): `pyproject.toml` pins it, so that
everyone, the git hooks and CI run the same tools. uv installs Python 3.13 itself.

```sh
# Install uv 0.13.10 (macOS / Linux). On Windows:
#   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/0.13.10/install.ps1 | iex"
# Another version already installed? Switch with `uv self update 0.13.10`.
curl -LsSf https://astral.sh/uv/0.13.10/install.sh | sh

git clone https://github.com/AccelerationConsortium/ussolid-dbs.git
cd ussolid-dbs
uv sync
```

`unitelabs-bus` comes from UniteLabs' public GitLab package index, which `pyproject.toml` configures; no login
is needed.

Try it without a balance:

```sh
uv run config create --app ussolid_dbs:create_app      # writes config.json with every option
# set "simulation": true in config.json, then:
uv run connector start --app ussolid_dbs:create_app
```

The SiLA server listens on port 50052 on all network interfaces (`sila_server` in `config.json`). Point the
[SiLA Browser](https://gitlab.com/unitelabs/sila2/sila-browser) at it, or print the stable weight and stream
changes from a second terminal:

```sh
uv run python scripts/read_weight.py
```

In simulation a load of 25.4 g settles on the pan within a second and rests there.

## Connect a real balance

1. Set continuous output on the balance panel: hold COU until `CO-OFF` appears, press TARE, select `C5-`,
   press COU until `C5-0` appears, press TARE. Select grams with UNIT.

2. Connect the balance's RS232 port through an FTDI USB serial cable.

3. Find the port; the balance is marked with `*`:

   ```sh
   uv run python scripts/list_ports.py
   ```

4. In `config.json`, set `"simulation": false`. Leave `serial.port` empty to find the FTDI adapter by its USB
   ids, or set the port to pin it (`/dev/cu.usbserial-XXXXXXXX` on macOS, `/dev/ttyUSB0` on Linux, `COM3` on
   Windows).

5. Start the connector as above.

The balance always sends at 9600 baud, 8 data bits, no parity, 1 stop bit; leave `serial.baudrate` at 9600. See
[docs/protocol.md](docs/protocol.md) for the frame format and [docs/design.md](docs/design.md) for the design.

## SiLA features

| Feature | Fully qualified identifier | Endpoints | Defined execution errors |
| --- | --- | --- | --- |
| Weighing Service (published UniteLabs feature, implemented unchanged) | `io.unitelabs/weighing/WeighingService/v1` | Observable properties `Weight`, `TareWeight`; commands `GetStableWeight`, `Tare`, `TareStable`, `SetTareWeight` (≥ 0), `ClearTareWeight`, `Zero`, `ZeroStable` | `Unstable`, `Overloaded`, `Underloaded`, `NotInWeighingMode`, `UnsupportedUnit`, `DeviceNotConnected`, `NoReading` |
| Balance Status Provider (read-only) | `ca.accelerationconsortium/weighing/BalanceStatusProvider/v1` | Observable properties `Connected`, `Cadence`, `WeighingMode`, `DisplayUnit`, `LoadState`, `FramesPerSecond`; unobservable `OutputMode`, `Model` | none |
| Simulation Controller (SiLA core feature) | `org.silastandard/core/SimulationController/v1` | Commands `StartSimulationMode`, `StartRealMode`; property `SimulationMode` | `StartSimulationModeFailed`, `StartRealModeFailed` |

All weights are in gram as SiLA `Real` values. Every enumeration (`Cadence`, `WeighingMode`, `LoadState`,
`OutputMode`, `DisplayUnit`) is a string with a `Set` constraint, so a client can discover the possible values.
Every error description names the cause and what the operator should do; the runtime message adds the situation
(value, unit, timeout, raw frame).

The commands are unobservable on purpose: a stable weighing completes in about a second, so there is no
progress worth reporting.

### Software tare and zero

The balance accepts no commands, so zero and tare are emulated by the server:

```text
net = displayed value in gram − zero offset − tare weight
```

- `Zero` / `ZeroStable` take the current (stable) displayed value as the zero offset and clear the tare.
- `Tare` / `TareStable` store the current (stable) value above the zero offset as the tare weight.
- `SetTareWeight` stores a value of your own (negative values are rejected before execution);
  `ClearTareWeight` stores 0.
- `Weight`, `GetStableWeight` and `TareWeight` report the result; the display of the balance never changes.

Pressing TARE or ZERO on the balance panel changes the displayed value directly and is therefore invisible to
the server: after a panel tare, the server's net weight simply follows the new display value. Switching between
real and simulated balance clears the zero offset and the tare weight, because they belonged to the previous
source of readings. In counting or percent mode (UNIT / COU keys) every weighing endpoint fails with
`NotInWeighingMode` until a mass unit is displayed again; mass units without a known gram factor (`TAR`, `PKT`,
`TMR`, `gsm`) fail with `UnsupportedUnit`.

Keep the balance on g; T and ct were checked as well. The tested USS-DBS51 sends its oz and lb readings with the
code `ct`, so the server converts them as carats and reports a weight that is far too small, and nothing in the
frame shows the mistake. Right after a unit switch, `Weight` can show one value with the decimal point in the
wrong place; `GetStableWeight` never returns it. Lifting the pan off is not an error either: the balance sends
the weight of the pan as an ordinary negative weight (−198.0 g on the tested unit).

`Weight` sends a value for every reading that differs from the previous one. The subscription ends with a
defined execution error when the balance reports overload or underload, leaves the weighing mode, falls silent
in continuous output mode or gets disconnected; subscribe again once the cause is resolved.

### Connection handling

The server starts without a balance: if the serial port cannot be opened or sends no readings, the endpoints
raise `DeviceNotConnected` and the server keeps trying in the background. A connection lost while running is
reopened in the background as well. The server never gives up: it waits `serial.reconnect_delay` seconds
(5 s by default) before the first attempt and doubles the wait after every failure, up to
`serial.reconnect_max_delay` (60 s). It logs one warning when the balance goes away, a reminder at most every
ten minutes while it stays away, and a line when it is back. `Connected` in the status feature shows the state;
there are no connect or disconnect commands.

The connector opens the serial port exclusively. While it runs, no other program can read the balance, and a
second program such as the hardware tests or `scripts/capture_raw.py` stops at once with "in use by another
program". The other way round, if another program holds the port, the connector reports `DeviceNotConnected`
with the same message and keeps trying until the port is free.

### Simulation

With `"simulation": true` in the configuration, or after `StartSimulationMode`, readings come from the
transport-level simulation of the I/O layer: a load of 25.4 g settles on the pan within a second and rests
there, at ten readings per second. Every feature behaves exactly as with a real balance. `StartRealMode` opens
the serial port and switches back; if the balance cannot be opened it fails with `StartRealModeFailed` and the
server stays in simulation mode. Subscriptions to weights and status values survive a switch.

With `"load_sequence_g": [25.4, 26.8, 28.2]` the simulated load changes instead: every `GetStableWeight` returns
the next value of the list, and the last one repeats. A workflow that weighs a plate, adds liquid and weighs it
again then sees the mass grow, as on the real balance. The sequence starts again from its first value at every
`StartSimulationMode`. Readings that are not stable weights (`Weight` subscriptions, the tare and zero commands)
do not advance it.

### Configuration

`uv run config create --app ussolid_dbs:create_app` writes `config.json` with every option and its default;
`uv run config show --app ussolid_dbs:create_app` prints the schema. Add `--path <file>` to use another location
(`.yaml` works too) and start the connector with `--config-path <file>`. The sections added by this connector:

```json
{
  "serial": {
    "port": "",
    "baudrate": 9600,
    "vendor_id": 1027,
    "product_id": 24577,
    "serial_number": null,
    "reconnect_delay": 5.0,
    "reconnect_max_delay": 60.0
  },
  "weighing": {
    "output_mode": "Continuous",
    "stable_timeout": 5.0,
    "reading_timeout": 2.0,
    "stability_window": 10,
    "stability_tolerance": 0.1,
    "stability_min_span": 0.5,
    "model": "USS-DBS51"
  },
  "simulation": false,
  "load_sequence_g": null
}
```

- `serial.port` empty means: find the port by `vendor_id` / `product_id` (the FTDI adapter, as decimal numbers)
  and optionally `serial_number`. Set the port to pin it.
- `serial.reconnect_delay` and `serial.reconnect_max_delay` are the first and the longest wait between attempts
  to open the balance.
- `weighing.output_mode` must match the panel setting: `Continuous` (menu `C5-0`) or `Key` (menu `C5-2`, one
  reading per press of the UNIT key; the weighing commands then wait for the operator).
- The stability settings define when a weight counts as stable: `stability_window` consecutive readings within
  `stability_tolerance` gram, spanning at least `stability_min_span` seconds.
- `simulation` starts the server in simulation mode.
- `load_sequence_g` is a list of loads in gram for the simulation mode, one per stable weight; `null` keeps the
  constant load of 25.4 g.

Invalid values (a baud rate of 300, a negative timeout, an unknown output mode, a longest wait shorter than the
first, an unknown key) are rejected when the configuration is loaded.

### Logging

The server logs through `structlog`; the `logging` section of the configuration is a standard `logging.config`
dictionary, and it also sets the log level. For a rotating log file under your home directory (the path is not
expanded, write it out):

```json
{
  "logging": {
    "version": 1,
    "disable_existing_loggers": false,
    "handlers": {
      "file": {
        "class": "unitelabs.cdk.logging.RotatingStructlogHandler",
        "filename": "/Users/<you>/.unitelabs/ussolid-dbs/connector.log",
        "maxBytes": 52428800,
        "backupCount": 5,
        "encoding": "utf-8",
        "level": "INFO"
      },
      "console": {
        "class": "unitelabs.cdk.logging.ConsoleHandler",
        "stream": "ext://sys.stderr",
        "level": "INFO"
      }
    },
    "root": {"level": "INFO", "handlers": ["file", "console"]}
  }
}
```

Each file holds 50 MB; the five previous files are kept. Without a `logging` section `connector start` logs to
`./logs/connector.log` and the console.

## Verified hardware

| Balance | Adapter | Host | Status |
| --- | --- | --- | --- |
| USS-DBS51 (0.1 g) | FTDI FT232 RS232 cable | macOS | Hardware tests and SiLA server checked on 2026-10-14 and 2026-11-30 |

Negative values, the units g, T, ct and PKT, a removed pan and a power cycle have been recorded from a real
balance and are replayed in the tests; kg, overload, counting and percent mode have not.
[docs/hardware_acceptance.md](docs/hardware_acceptance.md) has the full record and the open questions.

## Using the I/O layer without SiLA

The I/O layer in `src/ussolid_dbs/io/` turns the serial stream into readings and works without a SiLA server:

```python
import asyncio

from ussolid_dbs.io import UssDbsBalanceProtocol


async def main() -> None:
    # The port is found through the USB ids of the FTDI adapter;
    # pass serial=SerialSettings(port="/dev/...") to pin it.
    async with UssDbsBalanceProtocol() as balance:
        reading = await balance.wait_for_stable_reading(timeout=5.0)
        print(reading.value, reading.unit.code, reading.value_in_gram)


asyncio.run(main())
```

What the layer provides:

- `FrameDecoder` and `parse_frame`: byte stream to `Reading` (exact `Decimal` value, `Unit`, raw frame,
  timestamps), resynchronising on partial frames and garbage.
- `Unit` with gram conversion factors, and `WeighingMode` (weighing, counting, percent) derived from the unit
  field.
- `StabilityDetector`: the frame carries no stability flag, so a reading is stable when ten consecutive readings
  agree within 0.1 g over at least 0.5 s (configurable).
- `CadenceClassifier`: streaming, sporadic, silent or unknown, from frame timing. The output mode (continuous or
  key output) cannot be detected on the wire and is configured.
- `UssDbsBalanceProtocol`: port resolution by USB ids, validation on open, background reconnection
  (`ReconnectPolicy`), `wait_for_reading`, `wait_for_stable_reading`, subscriptions, overload and underload
  faults, stream statistics. `SerialSettings` and `StreamSettings` group its options.
- `simulation`: scenarios (`constant`, `settle`, `drift`, `step_load`, `overload`, `silence`, `key_presses`)
  played by an in-process transport (`create_simulated_connection`) or written to a pseudo terminal
  (`PtyBalanceEmitter`).
- `capture`: `record` the balance read-only into `.bin` plus `.jsonl` timing files, `load_capture` them back,
  and `simulation.replay` plays a recording through the protocol at its real timing, so every hardware session
  becomes an offline test.

## Running in production

Install without the development tools and start the connector:

```sh
uv sync --locked --no-dev
uv run --locked --no-dev connector start --app ussolid_dbs:create_app --config-path config.json
```

To encrypt the connection with TLS, generate a certificate and key; the command offers to add them to the
configuration:

```sh
uv run --with cryptography certificate generate --config-path config.json
```

It writes `cert.pem` and `key.pem` to the current directory (`--target` changes that); `--embed` writes their
contents into the configuration instead. Clients need only `cert.pem`; never share `key.pem`.

## Contribute

Set up the development environment and the git hooks:

```sh
uv sync
uv run pre-commit install
```

`./scripts/check.sh` is the quality gate, the same one CI runs: the lockfile check, ruff (lint, including the
complexity limits, and format), ty, markdown lint (rumdl), file hygiene, and the tests with a 90% coverage
floor. Every tool runs at the version pinned in `uv.lock`.

```sh
./scripts/check.sh
uv run connector dev --app ussolid_dbs:create_app     # restarts on every saved change
```

The tests need no hardware and no SiLA server. Hardware tests are opt-in: switch the balance on, let it warm up,
set continuous output and grams (see above), empty the pan and press TARE. Plug in the FTDI adapter and **stop
the connector**, which holds the serial port, then:

```sh
uv run pytest -m hardware -v                                       # finds the port by USB ids
USS_DBS_PORT=/dev/cu.usbserial-XXXX uv run pytest -m hardware -v   # or pin the port
```

Add `--record-captures` to save every byte received as a new golden file under `tests/io_layer/fixtures/frames/`.
The reconnect test needs an operator and is enabled with `USS_DBS_MANUAL=1`. To record a new fixture, for
example of counting mode, stop the connector and run the following; the files land in
`tests/io_layer/fixtures/frames/`:

```sh
uv run python scripts/capture_raw.py --seconds 30 --name counting_pcs
```

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/); a hook checks them.

### Releasing

1. On a branch `release/vX.Y.Z`, run `uv run cz bump --files-only --yes` to set the version in `pyproject.toml`
   and `uv.lock`, and commit.
2. Open a pull request. After it is merged, tag `main` with `vX.Y.Z`, push the tag and create the GitHub
   release; "Generate release notes" lists the merged pull requests.

## Contact

Please report bugs and ideas in the [issue tracker](https://github.com/AccelerationConsortium/ussolid-dbs/issues).
