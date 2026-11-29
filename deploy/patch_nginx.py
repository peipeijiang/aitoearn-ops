#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path


START = "        # BEGIN AITOEARN_OPS"
END = "        # END AITOEARN_OPS"


def patch(nginx_path: Path, snippet_path: Path, container: str, dry_run: bool) -> int:
    original = nginx_path.read_text(encoding="utf-8")
    snippet = snippet_path.read_text(encoding="utf-8").rstrip() + "\n"
    marker = re.compile(
        rf"{re.escape(START)}.*?{re.escape(END)}\n?", re.DOTALL
    )
    if marker.search(original):
        updated, count = marker.subn(snippet, original, count=1)
    else:
        anchors = ["        location / {\n", "        location /oss/ {"]
        anchor = next((item for item in anchors if item in original), None)
        if anchor is None:
            print("找不到可插入的 Nginx location 锚点", file=sys.stderr)
            return 2
        updated = original.replace(anchor, snippet + anchor, 1)
        count = 1
    if updated == original and marker.search(original):
        print("Nginx Ops 路由已是最新版本")
        return 0
    if dry_run:
        print(updated)
        return 0
    backup = nginx_path.with_name(
        f"{nginx_path.name}.bak-ops-{datetime.now():%Y%m%d-%H%M%S}"
    )
    shutil.copy2(nginx_path, backup)
    nginx_path.write_text(updated, encoding="utf-8")
    check = subprocess.run(
        ["docker", "exec", container, "nginx", "-t"],
        text=True,
        capture_output=True,
    )
    if check.returncode != 0:
        nginx_path.write_text(original, encoding="utf-8")
        print(check.stdout, file=sys.stderr)
        print(check.stderr, file=sys.stderr)
        print("Nginx 配置检查失败，已恢复原文件", file=sys.stderr)
        return check.returncode
    reload_result = subprocess.run(
        ["docker", "exec", container, "nginx", "-s", "reload"],
        text=True,
        capture_output=True,
    )
    if reload_result.returncode != 0:
        print(reload_result.stdout, file=sys.stderr)
        print(reload_result.stderr, file=sys.stderr)
        return reload_result.returncode
    print(f"Nginx 路由已应用（更新 {count} 段），备份：{backup}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="幂等写入 AiToEarn Ops Nginx 路由")
    parser.add_argument("--nginx", type=Path, default=Path("/home/gxwang9/AiToEarn/nginx/nginx.conf"))
    parser.add_argument("--snippet", type=Path, default=Path(__file__).with_name("nginx-ops.conf"))
    parser.add_argument("--container", default="aitoearn-nginx")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return patch(args.nginx, args.snippet, args.container, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

