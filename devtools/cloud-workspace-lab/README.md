# 云工作区离线界面实验室

用于验证工作区页面的布局、选择状态、会话倒计时及维护测试记录。六条工作区与所有网络地址、结果和会话均由本地合成数据产生。

## 本地运行

直接在浏览器中打开 `index.html`，或使用绑定到 loopback 的静态服务器。

```sh
python -m http.server 8765 --bind 127.0.0.1 --directory devtools/cloud-workspace-lab
```

访问 http://127.0.0.1:8765/。同一个标签页刷新时保留合成状态，可通过「重置示例」恢复初始场景。

## 浏览器验收

使用已安装 Playwright 和 Chromium 的 Python 环境执行以下命令。

```sh
python devtools/cloud-workspace-lab/verify.py
python devtools/cloud-workspace-lab/verify.py --output /tmp/cloud-workspace-lab-evidence
```

验证覆盖宽屏和窄屏布局、筛选和多选、时长校验、模拟部分失败、重置、会话到期、刷新恢复、模拟批次明细与统计一致性，以及无网络请求。

页面使用独立静态资源、固定的示例身份及只读的 `.invalid` 网络标签，并通过 CSP 禁止网络连接。测试不访问实际账号、容器和生产 API。此目录仅供开发环境使用，生产 Dockerfile 仅复制 `app/` 目录。
