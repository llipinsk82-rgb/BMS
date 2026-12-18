"""Explicit, read-only service checks. No redirects, command execution or remote writes."""
import asyncio
from dataclasses import dataclass
import ipaddress
import re
import socket
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .models import CheckSpec, Observation, State, utc_now


def valid_host(host):
    if not isinstance(host, str) or not host or len(host)>253:
        raise ValueError("invalid host")
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", p)
               for p in host.rstrip(".").split(".")):
        raise ValueError("invalid hostname")


@dataclass(frozen=True, slots=True)
class ServiceSettings:
    check_id: str
    object_id: str
    kind: str
    host: str
    port: int | None = None
    url: str | None = None
    expected_text: str | None = None
    expected_status: int = 200
    expected_addresses: tuple[str, ...] = ()
    ca_file: Path | None = None
    interval: float = 30
    timeout: float = 5
    stale_after: float = 120

    def __post_init__(self):
        CheckSpec(self.check_id, self.object_id, self.interval, self.timeout, self.stale_after)
        valid_host(self.host)
        if self.kind not in ("http", "tcp", "dns", "tls") or self.timeout > 30:
            raise ValueError("invalid service type or timeout")
        if self.port is not None and (type(self.port) is not int or not 1 <= self.port <= 65535):
            raise ValueError("invalid port")
        if self.kind in ("tcp", "tls") and self.port is None:
            raise ValueError("port required")
        if self.kind == "http":
            p = urlsplit(self.url or "")
            if (p.scheme not in ("http", "https") or p.hostname != self.host.lower()
                    or p.username is not None or p.password is not None
                    or p.fragment or p.query or self.port is not None
                    or any(c.isspace() for c in self.url or "")):
                raise ValueError("HTTP URL must match the explicitly configured host")
            if not isinstance(self.expected_text, str) or not 1 <= len(self.expected_text.encode()) <= 4096:
                raise ValueError("HTTP content assertion required")
            if type(self.expected_status) is not int or not 200 <= self.expected_status <= 299:
                raise ValueError("expected successful HTTP status required")
        elif self.url is not None or self.expected_text is not None:
            raise ValueError("HTTP options on non-HTTP check")
        if not isinstance(self.expected_addresses, (tuple, list)) or len(self.expected_addresses)>32:
            raise ValueError("invalid DNS expectations")
        if self.expected_addresses and self.kind != "dns":
            raise ValueError("DNS expectations on non-DNS check")
        object.__setattr__(self, "expected_addresses",
                           tuple(str(ipaddress.ip_address(a)) for a in self.expected_addresses))
        if self.ca_file is not None and not isinstance(self.ca_file, Path):
            raise ValueError("invalid CA file")

    def spec(self):
        return CheckSpec(self.check_id, self.object_id, self.interval, self.timeout, self.stale_after)


def _caused_by_verification(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


async def probe_service(config: ServiceSettings, *, transport=None):
    """Use a fixed configured destination. Do not expose exception messages or response bodies."""
    try:
        context = ssl.create_default_context(cafile=str(config.ca_file) if config.ca_file else None)
    except (OSError, ValueError):
        return Observation(State.UNKNOWN, "service_ca_unavailable")
    try:
        async with asyncio.timeout(config.timeout):
            if config.kind == "http":
                async with httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False,
                                             timeout=config.timeout, transport=transport) as client:
                    async with client.stream("GET", config.url) as response:
                        if response.status_code != config.expected_status:
                            return Observation(State.CRITICAL, "http_status_mismatch", {"status_code": response.status_code})
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(body)+len(chunk)>262144:
                                return Observation(State.UNKNOWN, "http_response_too_large")
                            body.extend(chunk)
                        if config.expected_text.encode() not in body:
                            return Observation(State.CRITICAL, "http_content_mismatch")
                        return Observation(State.OK, "http_contract_met")
            if config.kind == "dns":
                rows = await asyncio.get_running_loop().getaddrinfo(config.host, None, type=socket.SOCK_STREAM)
                addresses = {str(ipaddress.ip_address(row[4][0])) for row in rows}
                if not addresses:
                    return Observation(State.CRITICAL, "dns_no_addresses")
                if config.expected_addresses and not set(config.expected_addresses) <= addresses:
                    return Observation(State.CRITICAL, "dns_address_mismatch", {"address_count":len(addresses)})
                return Observation(State.OK, "dns_resolved", {"address_count":len(addresses)})
            kwargs = {"ssl": context, "server_hostname": config.host} if config.kind == "tls" else {}
            _, writer = await asyncio.open_connection(config.host, config.port, **kwargs)
            try:
                if config.kind == "tcp":
                    return Observation(State.OK, "tcp_connected")
                cert = writer.get_extra_info("ssl_object").getpeercert()
                if not cert.get("notAfter"):
                    return Observation(State.UNKNOWN, "tls_expiry_unknown")
                days = (ssl.cert_time_to_seconds(cert["notAfter"])-utc_now())/86400
                state = State.CRITICAL if days <= 7 else State.WARNING if days <= 30 else State.OK
                return Observation(state, "tls_expiring" if days <= 30 else "tls_verified",
                                   {"days_until_expiry":days})
            finally:
                writer.close()
                # Closing is bounded by the enclosing timeout. A close error (e.g. a TLS server
                # greeting that arrives after close_notify) must not override the result.
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
    except (TimeoutError, httpx.TimeoutException):
        return Observation(State.CRITICAL, "service_timeout")
    except ssl.SSLCertVerificationError:
        return Observation(State.CRITICAL, "tls_verification_failed")
    except (OSError, httpx.TransportError) as exc:
        if _caused_by_verification(exc):
            # httpx wraps the certificate error in a ConnectError.
            return Observation(State.CRITICAL, "tls_verification_failed")
        return Observation(State.CRITICAL, "service_unreachable")
    except (ValueError, httpx.HTTPError):
        return Observation(State.UNKNOWN, "service_contract_error")
