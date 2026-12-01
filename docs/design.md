# Design decisions

The connector follows the SiLA feature design best practices: wire logic stays out of the features, the
server manages the connection itself, technical settings live in the configuration, and a simulation runs
at the transport level. The decisions below explain how.

## I/O layer (`src/ussolid_dbs/io/`)

| Decision | Rationale |
| --- | --- |
| One connector for the whole USS-DBS family that speaks the 14-byte frame. | Models from one vendor that share a protocol belong in one SiLA server. |
| The balance is modelled as a reading stream: `FrameDecoder` (bytes to frames) → `parse_frame` (frame to `Reading`) → a subject of readings. There is no command abstraction. | The device is output-only. |
| `UssDbsBalanceProtocol` overrides `data_received` and never passes frame bytes to the unitelabs-bus base class. | The base class logs a warning for every unmatched chunk, which would be ten warnings a second. |
| Opening the port counts as validated once one parseable frame arrives within the validation timeout (skipped in key output mode). | Gives a real device check without any command. |
| Stability is a software policy: `stability_window` consecutive readings within `stability_tolerance` gram, spanning at least `stability_min_span` seconds (defaults 10, 0.1 g, 0.5 s). | The frame has no stability bit; the manual quotes about 1.5 s to stabilise. |
| Values are `decimal.Decimal` in the I/O layer and become `float` only at the SiLA boundary. | Exact 0.1 g steps in tests and in the tare arithmetic. |
| Units are an enum keyed by the wire code, with gram factors for mass units. Unknown codes raise `UnsupportedUnit` with the raw frame. | No raw strings past the decoder; the raw frame helps support. |
| Three separate enums describe the state: `OutputMode` (configured), `Cadence` (observed from frame timing: streaming, sporadic, silent, unknown) and `WeighingMode` (observed from the unit field: weighing, counting, percent). The output mode is never inferred from silence. | Timing and the unit field are the only observable signals. |
| The simulation works at the transport level: scenarios played by an in-process transport, or written to a pseudo terminal behind a real serial transport. Recordings of the real balance can be replayed at their original timing. | Every feature behaves the same with and without hardware, and every hardware session can become an offline test. |
| Lost connections are retried for as long as the server runs, with a delay that doubles from `reconnect_delay` up to `reconnect_max_delay`. | Lab devices get switched off and unplugged; the server must recover without a restart. |

## SiLA features (`src/ussolid_dbs/features/`)

| Decision | Rationale |
| --- | --- |
| Implement the published UniteLabs `WeighingService` (`io.unitelabs/weighing/WeighingService/v1`) with its surface unchanged. Weights are gram as `float`. | Clients written for other balances work unchanged. |
| Tare and zero are emulated in the `Balance` facade: `net = gross − zero_offset − tare_weight`, in exact decimals. A tare pressed on the panel changes the display directly and is invisible to the server; the server description says so. | The hardware accepts no commands. |
| Readings that are not a mass in a known unit raise `NotInWeighingMode` (counting or percent mode) or `UnsupportedUnit`. Both are declared on every weighing endpoint, together with `DeviceNotConnected` and `NoReading`. | Expected failure modes are defined execution errors with a remedy, never boolean results. |
| A read-only `BalanceStatusProvider` (`ca.accelerationconsortium/weighing/BalanceStatusProvider/v1`) reports `Connected`, `Cadence`, `WeighingMode`, `DisplayUnit`, `LoadState`, `FramesPerSecond` (observable) and `OutputMode`, `Model`. Every enumeration is a string with a `Set` constraint. | Values that change are observable; clients can discover the possible values; no port or baud rate on a feature. |
| The core `SimulationController` switches the facade between the serial port and the simulation. `StartRealMode` fails with `StartRealModeFailed` when no balance can be opened. | Simulation is part of the server, not a separate build. |
| The facade owns the connection. The server starts without a balance and keeps trying in the background; endpoints raise `DeviceNotConnected` meanwhile. There are no connect or disconnect commands. | A stateless surface; the server manages the connection. |
| Tare and zero changes are serialised with an `asyncio.Lock` in the facade. | Inherited commands keep their execution mode; the lock gives the same guarantee. |
| The commands are unobservable. | A stable weighing completes in about a second; there is no progress worth reporting. |
| Feature tests call the registered endpoints directly on a simulated balance, without gRPC. | Every endpoint is tested without a server or hardware. |
