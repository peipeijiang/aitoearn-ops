#!/usr/bin/env python3
"""Stage a checked Nginx access-log patch and exact rollback; never reload Nginx."""
import hashlib
import os
from pathlib import Path
import sys

BASELINE_SHA256 = '804fd6038d049a3e76bee7b551bee6ff55e52f9b6eda382c896a028b9130359f'
OLD = b'''    log_format main '$remote_addr - $remote_user [$time_local] "$request" '\n                    '$status $body_bytes_sent "$http_referer" '\n                    '"$http_user_agent" "$http_x_forwarded_for"';'''
OLD_ERROR = b'error_log /var/log/nginx/error.log warn;'
API_LOCATION = b'''        location /api/ {
            rewrite ^/api/(.*)$ /$1 break;
            proxy_pass http://aitoearn-server:3002;
        }'''
CALLBACK_LOCATIONS = b'''        # Keep the /api/ rewrite and proxy behavior; suppress error-log URLs here.
        location = /api/v2/channels/relay/callback {
            error_log /dev/null warn;
            rewrite ^/api/(.*)$ /$1 break;
            proxy_pass http://aitoearn-server:3002;
        }
        location = /api/v2/channels/relay/callback/ {
            error_log /dev/null warn;
            rewrite ^/api/(.*)$ /$1 break;
            proxy_pass http://aitoearn-server:3002;
        }
'''
NEW = b"    log_format main '$time_iso8601 $status $body_bytes_sent $request_time';"


def stage(source: Path, output: Path, expected_hash: str = BASELINE_SHA256) -> None:
    original = source.read_bytes()
    if hashlib.sha256(original).hexdigest() != expected_hash:
        raise ValueError('unknown Nginx configuration version')
    if original.count(OLD) != 1:
        raise ValueError('expected main log format missing or ambiguous')
    if original.count(OLD_ERROR) != 1:
        raise ValueError('expected error log directive missing or ambiguous')
    if original.count(API_LOCATION) != 1:
        raise ValueError('expected API proxy location missing or ambiguous')
    patched = original.replace(OLD, NEW, 1).replace(API_LOCATION, CALLBACK_LOCATIONS + API_LOCATION, 1)
    # Refuse existing directories, so prior rollback data cannot be overwritten.
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    try:
        for name, content in (('nginx.conf.original', original), ('nginx.conf.patched', patched)):
            path = output / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(content)
    except BaseException:
        for path in output.iterdir():
            path.unlink()
        output.rmdir()
        raise


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('usage: build_nginx.py BASELINE_CONFIG NEW_OUTPUT_DIR')
    try:
        stage(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
