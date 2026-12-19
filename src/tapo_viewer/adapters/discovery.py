"""Lightweight stdlib UDP ONVIF WS-Discovery probe for Tapo C210 LAN discovery.

Manual IP entry remains the default; this probe is strictly opt-in from the
Preferences dialog or CLI probe and enforces a hard 2-second bounded timeout.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

WS_DISCOVERY_MULTICAST_ADDR = "239.255.255.250"
WS_DISCOVERY_PORT = 3702

_PROBE_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
            xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
            xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
            xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <e:Header>
    <w:MessageID>uuid:{message_id}</w:MessageID>
    <w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
    <w:Action a:mustUnderstand="true" xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>
  </e:Header>
  <e:Body>
    <d:Probe>
      <d:Types>dn:NetworkVideoTransmitter</d:Types>
    </d:Probe>
  </e:Body>
</e:Envelope>"""


@dataclass(frozen=True, slots=True)
class DiscoveredCamera:
    """An ONVIF-capable camera discovered on the local LAN."""

    host: str
    onvif_port: int = 2020
    name: str = ""
    hardware: str = ""
    xaddrs: tuple[str, ...] = ()
    is_tapo: bool = False


def build_ws_discovery_probe(message_id: str | None = None) -> bytes:
    """Return a WS-Discovery XML Probe payload for ONVIF NetworkVideoTransmitter."""
    msg_id = message_id or str(uuid.uuid4())
    return _PROBE_TEMPLATE.format(message_id=msg_id).encode("utf-8")


def parse_ws_discovery_response(
    payload: bytes,
    source_ip: str,
) -> list[DiscoveredCamera]:
    """Parse a single WS-Discovery ``ProbeMatches`` UDP datagram."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return []

    found: list[DiscoveredCamera] = []
    for elem in root.iter():
        if elem.tag.split("}", 1)[-1] != "ProbeMatch":
            continue

        xaddrs_text = ""
        scopes_text = ""
        for child in elem.iter():
            local = child.tag.split("}", 1)[-1]
            if local == "XAddrs" and child.text:
                xaddrs_text = child.text.strip()
            elif local == "Scopes" and child.text:
                scopes_text = child.text.strip()

        xaddrs = tuple(tok for tok in xaddrs_text.split() if tok)
        host = source_ip
        port = 2020
        for addr in xaddrs:
            parsed = urlparse(addr)
            if parsed.hostname:
                host = parsed.hostname
                if parsed.port:
                    port = parsed.port
                break

        name = ""
        hardware = ""
        for scope in scopes_text.split():
            lowered = scope.lower()
            if "onvif://www.onvif.org/name/" in lowered:
                name = unquote(scope.split("/name/", 1)[-1]).replace("_", " ")
            elif "onvif://www.onvif.org/hardware/" in lowered:
                hardware = unquote(scope.split("/hardware/", 1)[-1])

        combined = f"{name} {hardware} {scopes_text} {xaddrs_text}".lower()
        is_tapo = ("tapo" in combined) or ("tp-link" in combined) or (port == 2020)
        found.append(
            DiscoveredCamera(
                host=host,
                onvif_port=port,
                name=name or (f"Tapo ({host})" if is_tapo else f"ONVIF Camera ({host})"),
                hardware=hardware,
                xaddrs=xaddrs,
                is_tapo=is_tapo,
            )
        )
    return found


def discover_onvif_cameras(
    timeout_s: float = 2.0,
    *,
    multicast_addr: str = WS_DISCOVERY_MULTICAST_ADDR,
    multicast_port: int = WS_DISCOVERY_PORT,
) -> list[DiscoveredCamera]:
    """Send a bounded UDP WS-Discovery probe on the local LAN and return matches.

    Always finishes within ``timeout_s`` (clamped to ``[0.2, 5.0]`` seconds) and
    degrades cleanly to ``[]`` if multicast UDP is blocked (e.g. sandbox/offline).
    """
    bounded_timeout = max(0.2, min(5.0, float(timeout_s)))
    probe_bytes = build_ws_discovery_probe()
    results_by_host: dict[str, DiscoveredCamera] = {}

    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        except OSError:
            pass
        sock.bind(("", 0))
        sock.sendto(probe_bytes, (multicast_addr, multicast_port))

        deadline = time.monotonic() + bounded_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(remaining, 0.25))
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break

            source_ip = addr[0]
            for cam in parse_ws_discovery_response(data, source_ip):
                existing = results_by_host.get(cam.host)
                if existing is None or (cam.is_tapo and not existing.is_tapo):
                    results_by_host[cam.host] = cam
    except OSError as exc:
        logger.debug("ONVIF WS-Discovery unavailable: %s", exc)
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    return sorted(
        results_by_host.values(),
        key=lambda c: (not c.is_tapo, c.host),
    )


async def async_discover_onvif_cameras(timeout_s: float = 2.0) -> list[DiscoveredCamera]:
    """Async wrapper running ``discover_onvif_cameras`` off the main thread."""
    return await asyncio.to_thread(discover_onvif_cameras, timeout_s)


__all__ = [
    "DiscoveredCamera",
    "WS_DISCOVERY_MULTICAST_ADDR",
    "WS_DISCOVERY_PORT",
    "async_discover_onvif_cameras",
    "build_ws_discovery_probe",
    "discover_onvif_cameras",
    "parse_ws_discovery_response",
]
