"""Minimal HTTP CONNECT proxy for verifying container egress rules.

Not a production proxy: it only exists so the kill-switch test can prove traffic
leaves through the configured address instead of the container's own route.
"""
from __future__ import annotations

import argparse
import asyncio
import socket

async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()

async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    try:
        request_line = await asyncio.wait_for(client_reader.readline(), timeout=15)
        if not request_line.upper().startswith(b"CONNECT "):
            client_writer.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            await client_writer.drain()
            client_writer.close()
            return
        target = request_line.split()[1].decode()
        host, _, port = target.rpartition(":")
        while True:
            line = await client_reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        upstream_reader, upstream_writer = await asyncio.open_connection(host, int(port))
        client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await client_writer.drain()
        await asyncio.gather(
            pipe(client_reader, upstream_writer),
            pipe(upstream_reader, client_writer),
        )
    except Exception:  # noqa: BLE001 - a test proxy must never crash the harness
        try:
            client_writer.close()
        except Exception:
            pass

async def main(host: str, port: int) -> None:
    server = await asyncio.start_server(handle, host, port)
    print(f"connect proxy listening on {host}:{port}", flush=True)
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    args = parser.parse_args()
    socket.setdefaulttimeout(30)
    asyncio.run(main(args.host, args.port))
