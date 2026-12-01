#!/usr/bin/env python3
"""Run disposable, network-isolated Nginx containers; only synthetic values are used.

Run with NGINX_IMAGE set to the already-local production image ID. Never mounts
production configuration, volumes, networks, or ports. Requires Docker access.
"""
import base64
import os
import subprocess
import time
import uuid

IMAGE = os.environ['NGINX_IMAGE']
MARKERS = ('SYNTHETIC_TICKET_404', 'SYNTHETIC_TICKET_502', 'SYNTHETIC_STATIC_404', 'SYNTHETIC_FORWARDED')


def docker(*args, check=True):
    return subprocess.run(['docker', *args], check=check, capture_output=True, text=True, timeout=20)


def exercise(error_target):
    name = 'codex-nginx-log-test-' + uuid.uuid4().hex[:16]
    config = f'''worker_processes 1;
pid /tmp/nginx.pid;
error_log {error_target} warn;
events {{ worker_connections 64; }}
http {{
  log_format main '$time_iso8601 $status $body_bytes_sent $request_time';
  access_log /tmp/access.log main;
  server {{ listen 127.0.0.1:18081; location = /api/probe {{ return 200 "$request_method|$request_uri"; }} location / {{ return 404; }} }}
  server {{ listen 127.0.0.1:18080; root /tmp/no-files;
    location /api/ {{ proxy_pass http://127.0.0.1:18081; }}
    location /down/ {{ proxy_pass http://127.0.0.1:18999; }}
  }}
}}
'''
    encoded = base64.b64encode(config.encode()).decode()
    command = f"echo {encoded} | base64 -d > /tmp/test.conf; exec nginx -c /tmp/test.conf -g 'daemon off;'"
    try:
        docker('run', '-d', '--pull', 'never', '--network', 'none', '--tmpfs', '/tmp', '--name', name, IMAGE, 'sh', '-c', command)
        for _ in range(100):
            ready = docker('exec', name, 'sh', '-c', 'test -f /tmp/nginx.pid', check=False)
            if ready.returncode == 0:
                break
            time.sleep(0.05)
        else:
            raise AssertionError('isolated Nginx did not start')
        cases = [('/api/v2/channels/relay/callback?ticket=' + MARKERS[0], '404'),
                 ('/down/callback?ticket=' + MARKERS[1], '502'),
                 ('/callback?ticket=' + MARKERS[2], '404')]
        for path, status in cases:
            post = ['--post-data=synthetic'] if path.startswith('/api/') else []
            result = docker('exec', name, 'wget', '-S', '-O', '/dev/null', *post, 'http://127.0.0.1:18080' + path, check=False)
            if f' {status} ' not in result.stderr:
                raise AssertionError(f'expected HTTP {status}, got exit {result.returncode}')
        forwarded = docker('exec', name, 'wget', '-q', '-O', '-', '--post-data=synthetic', 'http://127.0.0.1:18080/api/probe?ticket=' + MARKERS[3]).stdout
        assert forwarded == 'POST|/api/probe?ticket=' + MARKERS[3], 'proxy changed request URI or method'
        access = docker('exec', name, 'cat', '/tmp/access.log').stdout
        error = docker('exec', name, 'sh', '-c', 'if test -f /tmp/error.log; then cat /tmp/error.log; fi').stdout
        container_logs = docker('logs', name).stderr
        assert all(x not in access for x in MARKERS)
        return error + container_logs
    finally:
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    before = exercise('/tmp/error.log')
    assert MARKERS[1] in before and MARKERS[2] in before, 'baseline did not reproduce the 502 and static 404 leak'
    after = exercise('/dev/null')
    assert all(x not in after for x in MARKERS), 'sensitive marker appeared in error output'
    print('isolated same-image Nginx: API callback 404, proxy 502, static 404, baseline leak and patched logs verified')
