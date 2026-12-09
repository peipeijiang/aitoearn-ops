# 侧栏接入：ops 工作台

## 目标

在 AiToEarn 工作台侧栏第一位加「ops工作台」，点进去打开 `/ops/`。web 前端只保留了部分源码，无法直接改 Next 的 nav 配置，所以在 nginx 层注入。

## 实现

`/home/gxwang9/AiToEarn/nginx/nginx.conf`，`location /`：

```nginx
location /_next/ {
    proxy_pass http://aitoearn-web:3000;
}
location / {
    proxy_pass http://aitoearn-web:3000;
    proxy_set_header Accept-Encoding "";
    sub_filter_once on;
    sub_filter '</body>' '<script>…见服务器配置…</script></body>';
}
```

要点：

- `Accept-Encoding ""` 必须加，Next 默认 gzip，压缩体 `sub_filter` 摸不到；`/_next/` 单独放行，静态资源保持压缩。
- 脚本在 `load` 之后 1.5 s 才插入。React 水合会重建 nav 子树，直接改 SSR HTML 会被冲掉，早期插入还会触发 React #418。
- 节点按 `[data-testid^=sidebar-nav-item-cloudWorkspace]` 的类名克隆一份非选中态，保证圆角、字号、hover 与现有条目一致。
- `MutationObserver` 兜底：路由切换或重渲染后自动补回。

## 验收

```bash
curl -skL https://HOST/zh-CN | grep -c sidebar-nav-item-ops        # 1
# 浏览器：首项为 ops工作台，点击进 /ops/，页头「← 工作台」可返回
```

## 回滚

```bash
ls /home/gxwang9/AiToEarn/nginx/nginx.conf.bak-ops-workbench-*
cp <备份> nginx/nginx.conf && docker exec aitoearn-nginx nginx -s reload
```

## 以后

要让它像原生路由一样嵌在应用壳里（侧栏不消失），需要 web 仓库源码，加 `/ops-workbench` 页面 `<iframe src="/ops/">` 后重建 `aitoearn-web` 镜像。
