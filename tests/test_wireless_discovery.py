"""Discover an authenticated LAN phone through the same entry point as the UI."""

import asyncio
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class WirelessDiscoveryTests(unittest.TestCase):
    def setUp(self):
        import wireless
        self.wireless = wireless
        self.wireless.endpoints.clear()
        self.addCleanup(self.wireless.endpoints.clear)
        pairing = patch("pymobiledevice3.pair_records.get_preferred_pair_record", AsyncMock(return_value={"HostID": "test-host"}))
        pairing.start()
        self.addCleanup(pairing.stop)

    def test_trusted_phone_is_listed_without_usb_and_addresses_are_deduplicated(self):
        namespace = runpy.run_path(str(Path(__file__).parents[1] / "src/main.py"))
        clients = [SimpleNamespace(
            udid="trusted-phone", paired=True, port=62078,
            short_info={"Identifier": None, "DeviceName": "Phone", "ProductVersion": "18.7.7"},
            close=AsyncMock(),
        ) for _ in range(2)]

        async def browse(**kwargs):
            self.assertTrue(kwargs["only_paired"])
            for address, client in zip(("192.0.2.10", "192.0.2.11"), clients):
                yield address, client

        with patch("pymobiledevice3.usbmux.list_devices", AsyncMock(return_value=[])), patch(
            "pymobiledevice3.lockdown.get_mobdev2_lockdowns", browse,
        ):
            devices = asyncio.run(namespace["device_list"]())
        self.assertIn("trusted-phone", devices, "A trusted wireless phone must appear without a USB cable")
        self.assertEqual(len(devices["trusted-phone"]["Network"]), 1)
        self.assertEqual(devices["trusted-phone"]["Network"][0]["Identifier"], "trusted-phone")
        for client in clients:
            client.close.assert_awaited_once()

    def test_missed_broadcast_uses_authenticated_endpoint_and_never_lists_a_stale_one(self):
        self.wireless.endpoints["trusted-phone"] = ("192.0.2.10", 62078)
        client = SimpleNamespace(
            udid="trusted-phone", paired=True, hostname="192.0.2.10", port=62078,
            short_info={"Identifier": "trusted-phone"}, close=AsyncMock(),
        )

        async def silent_browse(**kwargs):
            if False:
                yield None

        create = AsyncMock(side_effect=[client, OSError("Device offline")])
        with patch("pymobiledevice3.lockdown.get_mobdev2_lockdowns", silent_browse), patch(
            "pymobiledevice3.lockdown.create_using_tcp", create,
        ):
            self.assertIn("trusted-phone", asyncio.run(self.wireless.discover()))
            self.assertEqual(asyncio.run(self.wireless.discover()), {})
        self.assertFalse(create.call_args.kwargs["autopair"])
        self.assertEqual(create.call_args.kwargs["identifier"], "trusted-phone")
        self.assertEqual(create.call_args.kwargs.get("pair_record"), {"HostID": "test-host"},
                         "TCP clients replace identifier with hostname, so the record must be passed explicitly")
        client.close.assert_awaited_once()

    def test_reassigned_ip_cannot_impersonate_a_remembered_device(self):
        self.wireless.endpoints["trusted-phone"] = ("192.0.2.10", 62078)
        stranger = SimpleNamespace(udid="other-phone", paired=True, close=AsyncMock())
        with patch("pymobiledevice3.lockdown.create_using_tcp", AsyncMock(return_value=stranger)):
            with self.assertRaisesRegex(RuntimeError, "pairing record"):
                asyncio.run(self.wireless.create_lockdown("trusted-phone"))
        stranger.close.assert_awaited_once()

    def test_tunnel_provider_keeps_iOS_17_0_to_17_3_wifi_connectable(self):
        from pymobiledevice3.exceptions import InvalidServiceError
        from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy

        lockdown = SimpleNamespace(close=AsyncMock())
        service = SimpleNamespace()
        missing_proxy = AsyncMock(side_effect=InvalidServiceError("InvalidService", "trusted-phone", "17.2"))
        with patch.object(self.wireless, "create_lockdown", AsyncMock(return_value=lockdown)), patch.object(
            CoreDeviceTunnelProxy, "create", missing_proxy,
        ), patch("pymobiledevice3.remote.tunnel_service.get_remote_pairing_tunnel_services",
                 AsyncMock(return_value=[service])) as browse:
            provider = asyncio.run(self.wireless.create_tunnel_provider("trusted-phone"))
        self.assertIs(provider.service, service)
        self.assertIsNone(provider.lockdown, "The RemotePairing service owns its own transport")
        self.assertEqual(browse.call_args.kwargs, {"udid": "trusted-phone", "first_address_only": True},
                         "The fallback must reach the selected device, not whoever answers first")
        lockdown.close.assert_awaited_once()

    def test_wifi_tunnel_without_any_provider_reports_the_required_iOS_version(self):
        from pymobiledevice3.exceptions import InvalidServiceError
        from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy

        lockdown = SimpleNamespace(close=AsyncMock())
        missing_proxy = AsyncMock(side_effect=InvalidServiceError("InvalidService", "trusted-phone", "17.2"))
        with patch.object(self.wireless, "create_lockdown", AsyncMock(return_value=lockdown)), patch.object(
            CoreDeviceTunnelProxy, "create", missing_proxy,
        ), patch("pymobiledevice3.remote.tunnel_service.get_remote_pairing_tunnel_services",
                 AsyncMock(return_value=[])):
            with self.assertRaisesRegex(RuntimeError, "17.4"):
                asyncio.run(self.wireless.create_tunnel_provider("trusted-phone"))
        lockdown.close.assert_awaited_once()

    def test_usbmux_network_entry_without_authenticated_endpoint_is_not_offered_as_wifi(self):
        namespace = runpy.run_path(str(Path(__file__).parents[1] / "src/main.py"))
        network_device = SimpleNamespace(serial="trusted-phone", devid=1, connection_type="Network")
        with patch.dict(namespace["device_list"].__globals__, device_info_cache={}), patch(
            "pymobiledevice3.usbmux.list_devices", AsyncMock(return_value=[network_device]),
        ), patch("wireless.discover", AsyncMock(return_value={})):
            devices = asyncio.run(namespace["device_list"]())
        self.assertEqual(devices, {},
                         "A usbmux Network entry cannot connect without an endpoint from authenticated discovery")

    def test_network_selection_reaches_the_network_session_and_rejects_invalid_types(self):
        namespace = runpy.run_path(str(Path(__file__).parents[1] / "src/main.py"))
        session = namespace["session"]
        connect = AsyncMock(return_value=("fd00::1", 1234))
        with patch.object(session, "connect", connect), namespace["app"].test_client() as client:
            response = client.post("/connect_device", json={
                "udid": "trusted-phone", "ios_version": "18.7.7", "connType": "Network",
            })
            self.assertEqual(response.status_code, 200)
            connect.assert_awaited_once_with("trusted-phone", "18.7.7", "Network")
            for value in ["TCP", [], None]:
                self.assertEqual(client.post("/connect_device", json={
                    "udid": "trusted-phone", "connType": value,
                }).status_code, 400)


if __name__ == "__main__":
    unittest.main()
