#!/usr/bin/env python3
"""Exercise synthetic proxy requests in disposable, network-isolated containers."""
import base64
import os
import subprocess
import time
import uuid

IMAGE = os.environ['NGINX_IMAGE']
CALLBACK = '/api/v2/channels/relay/callback'
MARKER = 'SYNTHETIC_CALLBACK_TICKET'
OTHER = 'SYNTHETIC_OTHER_DIAGNOSTIC'


def docker(*args, check=True):
    return subprocess.run(['docker', *args], check=check, capture_output=True, text=True, timeout=20)


def exercise(scoped, backend, suffix=''):
    name = 'codex-nginx-log-test-' + uuid.uuid4().hex[:16]
    port = 18999 if backend == '502' else 18081
    result_line = 'return 404;' if backend == '404' else 'return 200 "$request_method|$request_uri";'
    api = f'rewrite ^/api/(.*)$ /$1 break; proxy_pass http://127.0.0.1:{port};'
    exact = '' if not scoped else f'''location = {CALLBACK} {{ error_log /dev/null warn; {api} }}
    location = {CALLBACK}/ {{ error_log /dev/null warn; {api} }}'''
    config = f'''worker_processes 1;
pid /tmp/nginx.pid;
error_log /tmp/error.log warn;
events {{ worker_connections 64; }}
http {{
  log_format main '$time_iso8601 $status $body_bytes_sent $request_time';
  access_log /tmp/access.log main;
  server {{ listen 127.0.0.1:18081; location / {{ {result_line} }} }}
  server {{ listen 127.0.0.1:18080; root /tmp/no-files;
    {exact}
    location /api/ {{ {api} }}
  }}
}}
'''
    encoded = base64.b64encode(config.encode()).decode()
    command = f"echo {encoded} | base64 -d > /tmp/test.conf; exec nginx -c /tmp/test.conf -g 'daemon off;'"
    try:
        docker('run', '-d', '--pull', 'never', '--network', 'none', '--tmpfs', '/tmp', '--name', name, IMAGE, 'sh', '-c', command)
        for _ in range(100):
            if docker('exec', name, 'sh', '-c', 'test -f /tmp/nginx.pid', check=False).returncode == 0:
                break
            time.sleep(0.05)
        else:
            raise AssertionError('isolated Nginx did not start')
        path = CALLBACK + suffix + '?ticket=' + MARKER
        result = docker('exec', name, 'wget', '-S', '-O', '-', '--post-data=synthetic', 'http://127.0.0.1:18080' + path, check=False)
        expected = '200' if backend == 'ok' else backend
        if f' {expected} ' not in result.stderr:
            raise AssertionError(f'expected HTTP {expected}, got exit {result.returncode}')
        if backend == 'ok':
            assert result.stdout == 'POST|/v2/channels/relay/callback' + suffix + '?ticket=' + MARKER
        # An unrelated static 404 should continue to be logged by the global error sink.
        docker('exec', name, 'wget', '-q', '-O', '/dev/null', 'http://127.0.0.1:18080/' + OTHER, check=False)
        access = docker('exec', name, 'cat', '/tmp/access.log').stdout
        error = docker('exec', name, 'cat', '/tmp/error.log').stdout + docker('logs', name).stderr
        assert MARKER not in access
        assert OTHER in error, 'unrelated diagnostics were suppressed'
        return error
    finally:
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    assert MARKER in exercise(False, '502'), 'baseline did not reproduce callback 502 leak'
    for suffix in ('', '/'):
        for status in ('404', '502', 'ok'):
            assert MARKER not in exercise(True, status, suffix), f'callback log leak on {status}'
    print('isolated same-image Nginx: callback POST 404/502/success, both slash variants, rewrite/proxy and unrelated error logging verified')
