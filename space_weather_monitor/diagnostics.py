from __future__ import annotations

import platform
import socket
import ssl
import sys
from urllib.parse import urlparse

from . import __version__
from .noaa_client import (
    ALERTS_URL,
    FORECAST_URL,
    GEOMAG_OUTLOOK_URL,
    KP_FALLBACK_URL,
    KP_URL,
    NoaaClient,
    active_warning_max,
    authoritative_hold,
    select_operational_kp,
)
from .util import kp_class, utc_now


def run_diagnostics() -> int:
    now = utc_now()
    print("SPACE_WEATHER_MONITOR_DIAGNOSTIC=START")
    print(f"VERSION={__version__}")
    print(f"UTC_NOW={now.isoformat()}")
    print(f"PYTHON={sys.version.split()[0]}")
    print(f"PLATFORM={platform.platform()}")
    print(f"OPENSSL={ssl.OPENSSL_VERSION}")

    failed = False
    hostname = urlparse(KP_URL).hostname or "services.swpc.noaa.gov"
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)})
        print(f"DNS=PASS host={hostname} addresses={','.join(addresses)}")
    except OSError as exc:
        failed = True
        print(f"DNS=FAIL host={hostname} error={type(exc).__name__}:{exc}")

    client = NoaaClient(timeout_seconds=15, retry_count=1)
    values = {}
    checks = (
        ("KP_MINUTE", KP_URL, client.fetch_minute_kp),
        ("KP_OBSERVED", KP_FALLBACK_URL, client.fetch_observed_kp),
        ("FORECAST", FORECAST_URL, client.fetch_forecast),
        ("OUTLOOK", GEOMAG_OUTLOOK_URL, client.fetch_outlook),
        ("ALERTS", ALERTS_URL, client.fetch_alerts),
    )
    for name, url, operation in checks:
        try:
            value = operation()
            values[name] = value
            if name.startswith("KP_"):
                detail = f"kp={value.estimated_kp:.2f} class={kp_class(value.estimated_kp)} time={value.time_utc.isoformat()}"
            elif name == "FORECAST":
                detail = f"records={len(value)} latest={value[-1].time_utc.isoformat() if value else 'none'}"
            elif name == "OUTLOOK":
                detail = f"days={len(value.days)} issued={value.issued_at_utc.isoformat()}"
            else:
                warning = active_warning_max(value, now=now)
                warning_detail = (
                    f" active_warning_kp={warning.threshold_kp} valid_to={warning.valid_to_utc.isoformat()}"
                    if warning is not None and warning.valid_to_utc is not None
                    else " active_warning=none"
                )
                detail = f"geomagnetic_messages={len(value)}{warning_detail}"
            print(f"{name}=PASS {detail} url={url}")
        except Exception as exc:
            failed = True
            print(f"{name}=FAIL error={type(exc).__name__}:{exc} url={url}")

    operational = select_operational_kp(
        minute=values.get("KP_MINUTE"),
        observed=values.get("KP_OBSERVED"),
        forecast=values.get("FORECAST", []),
        now=now,
    )
    if operational is None:
        failed = True
        print("KP_OPERATIONAL=FAIL error=No usable Kp authority")
    else:
        print(
            "KP_OPERATIONAL=PASS "
            f"kp={operational.estimated_kp:.2f} class={kp_class(operational.estimated_kp)} "
            f"source={operational.source_kind} alerts_enabled={str(operational.drives_threshold_alerts).lower()} "
            f"time={operational.time_utc.isoformat()}"
        )

    hold_class, hold_reason = authoritative_hold(
        observed=values.get("KP_OBSERVED"),
        alerts=values.get("ALERTS", []),
        now=now,
    )
    if hold_class is None:
        print("KP_STATE_HOLD=NONE")
    else:
        print(f"KP_STATE_HOLD=ACTIVE class={hold_class} reason={hold_reason}")

    print(f"SPACE_WEATHER_MONITOR_DIAGNOSTIC={'FAIL' if failed else 'PASS'}")
    return 1 if failed else 0
