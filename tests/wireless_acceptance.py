"""Verify a real trusted Wi-Fi phone without changing its location or settings.

Run from the repository root:
    .venv/Scripts/python tests/wireless_acceptance.py --host PHONE_IP

The address selects the expected device; it is never used to seed discovery.
No device identifiers or pairing credentials are written to the report.
"""

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main
import wireless


def run(args):
    report = {"passed": False, "polls": [], "connections": []}
    output = ROOT / "build/wireless-acceptance.json"
    output.parent.mkdir(exist_ok=True)
    target = None
    try:
        with main.app.test_client() as client:
            for attempt in range(1, args.attempts + 1):
                started = time.monotonic()
                response = client.get("/device_status")
                assert response.status_code == 200, "Device status request failed"
                snapshot = response.get_json()
                if target is None:
                    matches = [udid for udid, endpoint in wireless.endpoints.items() if endpoint[0] == args.host]
                    assert len(matches) == 1, "Expected phone was not discovered automatically"
                    target = matches[0]
                phones = snapshot["devices"].get(target, {}).get("Network", [])
                assert len(phones) == 1, "Trusted Wi-Fi phone missing or duplicated"
                assert phones[0]["Identifier"] == target, "Wireless identity changed"
                result = {"poll": attempt, "found": True, "seconds": round(time.monotonic() - started, 2)}
                report["polls"].append(result)
                print(json.dumps(result), flush=True)
                if attempt < args.attempts:
                    time.sleep(args.interval)

            for cycle in range(1, args.connections + 1):
                response = client.post("/connect_device", json={
                    "udid": target, "ios_version": phones[0]["ProductVersion"], "connType": "Network",
                })
                assert response.status_code == 200 and response.get_json().get("rsd_data"), "Wi-Fi tunnel failed"
                time.sleep(args.hold)
                response = client.get("/device_status")
                snapshot = response.get_json()
                assert response.status_code == 200 and snapshot.get("udid") == target and snapshot.get("rsd_data"), "Wi-Fi tunnel lost during polling"
                main.session.runner.run(main.session.close())
                assert not main.session.is_connected(), "Disconnect did not release the tunnel"
                snapshot = client.get("/device_status").get_json()
                assert target in snapshot["devices"] and not snapshot["rsd_data"], "Disconnected phone could not be rediscovered"
                result = {"cycle": cycle, "held_seconds": args.hold, "connected": True, "rediscovered": True}
                report["connections"].append(result)
                print(json.dumps(result), flush=True)
        report["passed"] = True
    finally:
        main.session.runner.run(main.session.close())
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("PASS: repeated authenticated Wi-Fi discovery, tunnel lifetime and rediscovery", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--attempts", type=int, default=12)
    parser.add_argument("--interval", type=float, default=3)
    parser.add_argument("--connections", type=int, default=3)
    parser.add_argument("--hold", type=float, default=12)
    options = parser.parse_args()
    if options.attempts < 2 or options.connections < 1 or options.interval < 0 or options.hold < 10:
        parser.error("Use at least two polls, one connection, a nonnegative interval and a hold of at least 10 seconds")
    run(options)
