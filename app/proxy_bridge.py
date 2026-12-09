from __future__ import annotations

import asyncio
import base64
import fnmatch
import ipaddress
import struct
from typing import Any
from urllib.parse import unquote, urlsplit

_ALLOWED_SCHEMES = {"http", "https", "socks5", "socks5h"}


def looks_like_proxy(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    lower = text.lower()
    if any(lower.startswith(prefix) for prefix in ("http://", "https://", "socks5://", "socks5h://")):
        return True
    parts = text.split(":")
    if len(parts) in (2, 4) and parts[0] and parts[1].isdigit():
        port = int(parts[1])
        return 1 <= port <= 65535
    return False


def parse_proxy_config(
    server: str,
    username: str = "",
    password: str = "",
    domain_pattern: str = "",
) -> dict[str, str] | None:
    raw = (server or "").strip()
    if not raw:
        return None
    user = (username or "").strip()
    pwd = password or ""
    pattern = ",".join(part.strip().lower() for part in (domain_pattern or "").split(",") if part.strip())

    if "://" not in raw:
        parts = raw.split(":")
        if len(parts) == 4 and parts[0] and parts[1].isdigit():
            raw = f"http://{parts[0]}:{parts[1]}"
            if not user:
                user = parts[2].strip()
            if not pwd:
                pwd = parts[3]
        elif len(parts) == 2 and parts[0] and parts[1].isdigit():
            raw = f"http://{parts[0]}:{parts[1]}"
        else:
            raise ValueError("代理地址格式无效，请使用 http://host:port、socks5://host:port 或 host:port:user:pass")

    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES or not parsed.hostname:
        raise ValueError("仅支持 http、https 或 socks5 代理协议")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("代理地址不能包含路径或查询参数")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("代理端口无效") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValueError("代理地址必须包含有效端口（1–65535）")
    if scheme == "socks5h":
        scheme = "socks5"
    if parsed.username is not None and not user:
        user = unquote(parsed.username)
    if parsed.password is not None and not pwd:
        pwd = unquote(parsed.password)
    host = parsed.hostname
    host_fmt = f"[{host}]" if ":" in host else host
    clean_server = f"{scheme}://{host_fmt}:{port}"
    return {
        "scheme": scheme,
        "host": host,
        "port": str(port),
        "server": clean_server,
        "username": user,
        "password": pwd,
        "domain_pattern": pattern,
    }


def parse_exit_proxy(text: str, protocol: str = "socks5") -> dict[str, str]:
    """Turn a batch-login exit line `host:port:username:password` into a proxy config."""
    raw = (text or "").strip()
    scheme = (protocol or "socks5").strip().lower()
    if scheme not in {"socks5", "http"}:
        raise ValueError("协议只支持 socks5 或 http")
    if not raw:
        raise ValueError("缺少出口地址")
    if "://" in raw:
        parsed = parse_proxy_config(raw)
        if parsed is None:
            raise ValueError("缺少出口地址")
        return parsed
    parts = raw.split(":")
    host = parts[0].strip() if parts else ""
    port = parts[1].strip() if len(parts) > 1 else ""
    username = parts[2].strip() if len(parts) > 2 else ""
    password = ":".join(parts[3:]) if len(parts) > 3 else ""
    if not host:
        raise ValueError("缺少主机地址，格式应为 host:port:username:password")
    if not port:
        raise ValueError("缺少端口，格式应为 host:port:username:password")
    if not port.isdigit():
        raise ValueError("端口必须是数字")
    if not username:
        raise ValueError("缺少用户名，格式应为 host:port:username:password")
    if not password:
        raise ValueError("缺少密码，格式应为 host:port:username:password")
    parsed = parse_proxy_config(f"{scheme}://{host}:{port}", username, password)
    if parsed is None:
        raise ValueError("缺少出口地址")
    return parsed


def parse_relay_proxy(text: str) -> dict[str, str] | None:
    """Turn a batch-login relay line `host:port[:user:pass]` into a proxy config."""
    raw = (text or "").strip()
    if not raw:
        return None
    if "://" in raw:
        return parse_proxy_config(raw)
    parts = raw.split(":")
    if len(parts) == 2:
        return parse_proxy_config(f"{parts[0].strip()}:{parts[1].strip()}")
    if len(parts) == 3:
        raise ValueError("中转地址缺少密码，格式应为 host:port:user:pass")
    if len(parts) >= 4:
        return parse_proxy_config(
            f"{parts[0].strip()}:{parts[1].strip()}",
            parts[2].strip(),
            ":".join(parts[3:]),
        )
    raise ValueError("中转地址格式无效，请使用 host:port、host:port:user:pass 或已配置的节点名称")


def mask_proxy_label(proxy: dict[str, str] | None) -> str:
    if not proxy:
        return ""
    label = proxy["server"]
    if proxy.get("domain_pattern"):
        label += f" ({proxy['domain_pattern'][:40]})"
    return label


def _matches_domain(host: str, domain_pattern: str) -> bool:
    if not domain_pattern:
        return True
    host_l = (host or "").strip().lower().rstrip(".")
    for pat in domain_pattern.split(","):
        pat = pat.strip().lower()
        if not pat:
            continue
        if pat.startswith("*."):
            suffix = pat[2:]
            if host_l == suffix or host_l.endswith("." + suffix):
                return True
        elif fnmatch.fnmatch(host_l, pat):
            return True
    return False


def needs_local_bridge(proxy: dict[str, Any] | None) -> bool:
    if not proxy:
        return False
    if proxy.get("relay"):
        return True
    if proxy.get("domain_pattern"):
        return True
    return proxy.get("scheme") == "socks5" and bool(proxy.get("username") or proxy.get("password"))


async def _socks5_handshake_on_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    username: str,
    password: str,
    target_host: str,
    target_port: int,
) -> None:
    use_auth = bool(username or password)
    methods = bytes([0x05, 0x02, 0x00, 0x02]) if use_auth else bytes([0x05, 0x01, 0x00])
    writer.write(methods)
    await writer.drain()
    ver, method = await asyncio.wait_for(reader.readexactly(2), timeout=10)
    if ver != 0x05 or method == 0xFF:
        raise OSError("SOCKS5 代理拒绝握手或认证方式不受支持")
    if method == 0x02:
        u_bytes = username.encode("utf-8")[:255]
        p_bytes = password.encode("utf-8")[:255]
        writer.write(bytes([0x01, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
        await writer.drain()
        auth_ver, auth_status = await asyncio.wait_for(reader.readexactly(2), timeout=10)
        if auth_ver != 0x01 or auth_status != 0x00:
            raise OSError("SOCKS5 代理用户名或密码认证失败")
    try:
        ip_obj = ipaddress.ip_address(target_host)
        if ip_obj.version == 4:
            addr_part = bytes([0x01]) + ip_obj.packed
        else:
            addr_part = bytes([0x04]) + ip_obj.packed
    except ValueError:
        host_bytes = target_host.encode("idna")[:255]
        addr_part = bytes([0x03, len(host_bytes)]) + host_bytes
    req = bytes([0x05, 0x01, 0x00]) + addr_part + struct.pack("!H", target_port)
    writer.write(req)
    await writer.drain()
    head = await asyncio.wait_for(reader.readexactly(4), timeout=15)
    if head[0] != 0x05 or head[1] != 0x00:
        raise OSError(f"SOCKS5 连接目标失败（状态码 {head[1]}）")
    atyp = head[3]
    if atyp == 0x01:
        await asyncio.wait_for(reader.readexactly(6), timeout=10)
    elif atyp == 0x04:
        await asyncio.wait_for(reader.readexactly(18), timeout=10)
    elif atyp == 0x03:
        length = (await asyncio.wait_for(reader.readexactly(1), timeout=10))[0]
        await asyncio.wait_for(reader.readexactly(length + 2), timeout=10)


async def _open_socks5_tunnel(
    proxy_host: str,
    proxy_port: int,
    username: str,
    password: str,
    target_host: str,
    target_port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy_host, proxy_port), timeout=15)
    try:
        await _socks5_handshake_on_stream(reader, writer, username, password, target_host, target_port)
        return reader, writer
    except Exception:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        raise


async def _http_connect_on_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    username: str,
    password: str,
    target_host: str,
    target_port: int,
) -> None:
    target = f"[{target_host}]:{target_port}" if ":" in target_host else f"{target_host}:{target_port}"
    lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
    if username or password:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {token}")
    # No Proxy-Connection: resi-style gateways answer 400 to that deprecated
    # header, and RFC 7230 forbids it outright.
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    await writer.drain()
    header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
    status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin-1", errors="ignore")
    parts = status_line.split()
    if len(parts) < 2 or not parts[1].startswith("2"):
        raise OSError(f"HTTP 代理连接失败：{status_line}")


async def _open_http_connect_tunnel(
    proxy_host: str,
    proxy_port: int,
    username: str,
    password: str,
    target_host: str,
    target_port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy_host, proxy_port), timeout=15)
    try:
        await _http_connect_on_stream(reader, writer, username, password, target_host, target_port)
        return reader, writer
    except Exception:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        raise


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(32768)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except Exception:
            pass


_RELAY_ATTEMPTS = 2
_RELAY_SETTLE_SECONDS = 1.2


class LocalProxyBridge:
    """Ephemeral localhost HTTP proxy bridging to authenticated SOCKS5, domain-scoped, or relayed proxies."""

    def __init__(self, proxy: dict[str, Any], relay: dict[str, Any] | None = None):
        self.proxy = dict(proxy)
        if relay is None and isinstance(self.proxy.get("relay"), dict):
            relay = self.proxy["relay"]
        self.relay: dict[str, Any] | None = dict(relay) if relay is not None else None
        self._server: asyncio.AbstractServer | None = None
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self.port: int = 0

    @property
    def local_server_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sockets = self._server.sockets
        assert sockets
        self.port = sockets[0].getsockname()[1]
        return self.local_server_url

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
        for task in list(self._active_tasks):
            task.cancel()
        self._active_tasks.clear()
        self.proxy.clear()
        if self.relay is not None:
            self.relay.clear()

    async def _open_upstream(self, target_host: str, target_port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if not _matches_domain(target_host, self.proxy.get("domain_pattern", "")):
            return await asyncio.wait_for(asyncio.open_connection(target_host, target_port), timeout=15)
        scheme = self.proxy["scheme"]
        proxy_host = self.proxy["host"]
        proxy_port = int(self.proxy["port"])
        username = self.proxy.get("username", "")
        password = self.proxy.get("password", "")
        if self.relay is not None:
            return await self._open_relayed_upstream(target_host, target_port)
        if scheme == "socks5":
            return await _open_socks5_tunnel(proxy_host, proxy_port, username, password, target_host, target_port)
        return await _open_http_connect_tunnel(proxy_host, proxy_port, username, password, target_host, target_port)

    async def _open_relayed_upstream(
        self, target_host: str, target_port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Tunnel through the relay, then handshake the second hop on that stream.

        A relay that answers CONNECT before its own dial finishes (mihomo does)
        makes the second handshake race the upstream: the far proxy sees a
        request that arrives too early and answers 400.  Rebuilding the chain
        once after a short settle is cheaper than paying the delay every time.
        """
        assert self.relay is not None
        scheme = self.proxy["scheme"]
        proxy_host = self.proxy["host"]
        proxy_port = int(self.proxy["port"])
        username = self.proxy.get("username", "")
        password = self.proxy.get("password", "")
        relay_scheme = self.relay["scheme"]
        relay_host = self.relay["host"]
        relay_port = int(self.relay["port"])
        relay_user = self.relay.get("username", "")
        relay_pass = self.relay.get("password", "")
        last_error: Exception | None = None
        for attempt in range(_RELAY_ATTEMPTS):
            if relay_scheme == "socks5":
                reader, writer = await _open_socks5_tunnel(
                    relay_host, relay_port, relay_user, relay_pass, proxy_host, proxy_port
                )
            else:
                reader, writer = await _open_http_connect_tunnel(
                    relay_host, relay_port, relay_user, relay_pass, proxy_host, proxy_port
                )
            try:
                if attempt:
                    await asyncio.sleep(_RELAY_SETTLE_SECONDS)
                if scheme == "socks5":
                    await _socks5_handshake_on_stream(reader, writer, username, password, target_host, target_port)
                else:
                    await _http_connect_on_stream(reader, writer, username, password, target_host, target_port)
                return reader, writer
            except Exception as exc:  # noqa: BLE001 - retried once, then surfaced
                last_error = exc
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
        assert last_error is not None
        raise last_error
        if scheme == "socks5":
            return await _open_socks5_tunnel(proxy_host, proxy_port, username, password, target_host, target_port)
        return await _open_http_connect_tunnel(proxy_host, proxy_port, username, password, target_host, target_port)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
            lines = raw_head.decode("latin-1", errors="ignore").split("\r\n")
            if not lines or not lines[0]:
                return
            parts = lines[0].split()
            if len(parts) < 3:
                return
            method, target, version = parts[0].upper(), parts[1], parts[2]
            if method == "CONNECT":
                if target.startswith("["):
                    host_part, _, port_part = target[1:].partition("]:")
                else:
                    host_part, _, port_part = target.rpartition(":")
                target_port = int(port_part) if port_part.isdigit() else 443
                upstream_reader, upstream_writer = await self._open_upstream(host_part, target_port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
                return

            # Plain HTTP request forwarding
            parsed = urlsplit(target)
            host_part = parsed.hostname or ""
            target_port = parsed.port or 80
            if not host_part:
                for line in lines[1:]:
                    if line.lower().startswith("host:"):
                        hval = line.split(":", 1)[1].strip()
                        if ":" in hval and not hval.startswith("["):
                            host_part, p = hval.rsplit(":", 1)
                            if p.isdigit():
                                target_port = int(p)
                        else:
                            host_part = hval.strip("[]")
                        break
            if not host_part:
                return
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            upstream_reader, upstream_writer = await self._open_upstream(host_part, target_port)
            filtered_headers = [
                line for line in lines[1:]
                if line and not line.lower().startswith("proxy-")
            ]
            rebuilt = f"{method} {path} {version}\r\n" + "\r\n".join(filtered_headers) + "\r\n\r\n"
            upstream_writer.write(rebuilt.encode("latin-1"))
            await upstream_writer.drain()
            await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
        except Exception:
            try:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
            except Exception:
                pass
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
            writer.close()
            if task is not None:
                self._active_tasks.discard(task)
