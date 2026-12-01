"""
Read the weight from a running USS DBS Balance connector over SiLA.

Start the connector first, in another terminal, and wait until its log shows
``Server bound to '<hostname>:<port>'``::

    uv run connector start --app ussolid_dbs:create_app

The script prints one stable weight, then streams every change of the weight until Ctrl-C::

    uv run python scripts/read_weight.py --port 50052
"""

import asyncio

import click
import sila.client

WEIGHING_SERVICE = "io.unitelabs/weighing/WeighingService/v1"


async def read(hostname: str, port: int, *, stream: bool) -> None:
    """
    Connect to the connector, print the stable weight and optionally stream live values.

    Args:
      hostname: Host the connector listens on.
      port: Port the connector listens on.
      stream: Whether to keep printing weight changes after the stable weight.
    """

    client = sila.client.Client(sila.client.ClientConfig(hostname=hostname, port=port, tls=False))
    await client.open(timeout=10)
    try:
        stable = client.get_unobservable_command(f"{WEIGHING_SERVICE}/Command/GetStableWeight")
        response = await stable.execute()
        click.echo(f"Stable weight: {response['Weight']} g")

        if not stream:
            return

        click.echo("Streaming weight changes, press Ctrl-C to stop.")
        weight = client.get_observable_property(f"{WEIGHING_SERVICE}/Property/Weight")
        values = await weight.subscribe()
        try:
            async for value in values:
                click.echo(f"{value} g")
        finally:
            values.close()
    finally:
        await client.close()


@click.command()
@click.option("--hostname", default="127.0.0.1", show_default=True, help="Host the connector listens on.")
@click.option("--port", default=50052, show_default=True, type=int, help="Port the connector listens on.")
@click.option("--stream/--no-stream", default=True, show_default=True, help="Keep streaming weight changes.")
def main(hostname: str, port: int, *, stream: bool) -> None:
    """Print the stable weight from the connector, then stream weight changes until Ctrl-C."""

    try:
        asyncio.run(read(hostname, port, stream=stream))
    except KeyboardInterrupt:
        click.echo("Stopped.")


if __name__ == "__main__":
    main()
