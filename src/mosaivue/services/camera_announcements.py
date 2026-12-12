"""Listen for ONVIF Hello advertisements without probing LAN hosts."""
import socket
import time
from urllib.parse import urlsplit

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from ..schemas_onvif import validate_device_url


def advertised_service(data: bytes, sender: str) -> str | None:
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
        hello = root.find(".//{*}Hello")
        if hello is None or "NetworkVideoTransmitter" not in (hello.findtext("{*}Types") or ""):
            return None
        for url in (hello.findtext("{*}XAddrs") or "").split():
            if urlsplit(url).hostname == sender:
                return validate_device_url(url)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        return None
    return None


def listen(seconds: float = 6) -> list[str]:
    end = time.monotonic() + seconds
    found: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", 3702))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton("239.255.255.250") + socket.inet_aton("0.0.0.0"))
        while time.monotonic() < end and len(found) < 32:
            sock.settimeout(max(0.01, end - time.monotonic()))
            try:
                data, sender = sock.recvfrom(16384)
            except TimeoutError:
                break
            url = advertised_service(data, sender[0])
            if url:
                found.add(url)
    return sorted(found)
