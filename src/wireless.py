"""Authenticated Apple wireless discovery and an in-process network tunnel."""

import asyncio
import logging

logger = logging.getLogger("FuelLoc")
endpoints = {}


async def create_lockdown(udid):
    from pymobiledevice3.common import get_home_folder
    from pymobiledevice3.lockdown import create_using_tcp
    from pymobiledevice3.pair_records import get_preferred_pair_record

    endpoint = endpoints.get(udid)
    if endpoint is None:
        raise RuntimeError("Wireless device is unavailable. Unlock it and refresh the device list.")
    record = await get_preferred_pair_record(udid, get_home_folder())
    if record is None:
        raise RuntimeError("Pair this iPhone with this computer over USB before connecting wirelessly.")
    # TcpLockdownClient uses the hostname as its identifier, so load by UDID ourselves.
    client = await create_using_tcp(
        hostname=endpoint[0], port=endpoint[1], identifier=udid, pair_record=record,
        autopair=False, keep_alive=True,
    )
    if not client.paired or client.udid != udid:
        await client.close()
        raise RuntimeError("Wireless device did not accept this computer's pairing record.")
    return client


async def discover():
    from pymobiledevice3.lockdown import get_mobdev2_lockdowns

    found = {}

    async def remember(address, client):
        try:
            if client.paired and client.udid:
                endpoints[client.udid] = (address, client.port)
                found[client.udid] = {
                    **client.short_info, "Identifier": client.udid,
                    "ConnectionType": "Network", "userLocale": "Australia",
                }
        finally:
            await client.close()

    async def probe(udid):
        try:
            async with asyncio.timeout(2):
                client = await create_lockdown(udid)
                await remember(client.hostname, client)
        except Exception:
            pass  # A remembered address is only listed after a fresh authenticated response.

    async def browse():
        try:
            async with asyncio.timeout(5):
                async for address, client in get_mobdev2_lockdowns(only_paired=True, timeout=2):
                    await remember(address, client)
        except Exception as error:
            logger.warning("Wireless discovery could not finish: %s", error)

    # Revalidate known endpoints even when a multicast announcement is missed.
    await asyncio.gather(browse(), *(probe(udid) for udid in list(endpoints)))
    return found


async def create_tunnel_provider(udid):
    from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy
    from pymobiledevice3.remote.userspace_tunnel import TunnelProvider

    lockdown = await create_lockdown(udid)
    try:
        return TunnelProvider(await CoreDeviceTunnelProxy.create(lockdown), lockdown)
    except BaseException:
        await lockdown.close()
        raise
