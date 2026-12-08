# nginx-web + cloudflare-tunnel 合并 FPK

把 [chenpingonline/nginx-web](https://github.com/chenpingonline/nginx-web) 和
[latte03/cloudflare-tunnel](https://github.com/latte03/cloudflare-tunnel) 打进**一个 fnOS 安装包**：
使用独立应用身份 `appname=nginx-tunnel`（与原 nginx-web 是两个应用，需单独安装，不互相升级），一个 `cmd/main` 统一管理
`nginx-web-server`、`nginx`、`cloudflare-tunnel-server`、`cloudflared` 四个进程，
tunnel 页面经同源代理嵌入左侧面板，无跨域、无对外端口暴露。

## 上游项目

本仓库**不含任何上游源码**，只保存锁定版本（`sources.lock`）与集成补丁（`patches/`）：

| 项目 | 角色 | 链接 |
|---|---|---|
| nginx-web | 核心：Nginx 可视化管理（反代 / 证书 / 流量监控），Go + Vue | [chenpingonline/nginx-web](https://github.com/chenpingonline/nginx-web) |
| nginx-web-fnos | nginx-web 的原 FPK 打包仓库（打包脚本的上游参考） | [chenpingonline/nginx-web-fnos](https://github.com/chenpingonline/nginx-web-fnos) |
| cloudflare-tunnel | Cloudflare Tunnel 管理面板（Go server + Vue SPA） | [latte03/cloudflare-tunnel](https://github.com/latte03/cloudflare-tunnel) |

当前锁定：core `0.7.3` @ `6c5a863`、tunnel `2026.10.7-11` @ `d26ed4e`
（以 [`sources.lock`](sources.lock) 实时内容为准）。

## 设计要点

- **不复制上游源码**：`sources.lock` 锁定两个仓库的完整 commit + 版本；
  `scripts/resolve-sources.py` 按需克隆到 `.cache/sources/`（可复现）。
- **改动以补丁保存**：`patches/<source>/*.patch`，构建时由 `apply-patches.sh`
  应用；已应用会自动跳过，冲突则整个构建失败（防止产出"没集成"的假包）。
- **本地开发**：设 `NGINX_WEB_CORE` 和 `CLOUDFLARE_TUNNEL_SRC` 指向本地 checkout，
  跳过 lock 校验和补丁应用（假设你已手动改好）。
- **数据目录**：tunnel 数据放 `TRIM_PKGETC/cloudflare-tunnel/{config,data}`，
  复用 nginx-web 现有的卸载备份/升级恢复逻辑，不新增 data-share。
- **监听**：内部走 Unix Socket（`CT_LISTEN=unix:<path>`）+ 同源反向代理；
  对外 HTTP API 默认关闭，可在 tunnel 设置页开启并自定义端口（重启生效）。

## 目录

```
sources.lock                    两个上游的 commit/version + 包修订号
scripts/
  resolve-sources.py            按 lock 解析两个源码（支持本地 override）
  apply-patches.sh              幂等应用补丁
  version.py                    <core VERSION>-<revision>（fnpack 要求 x.y.z[-r]，全整数）
  build.sh                      全流程构建（fnpack 1.3.3, unsigned）
  verify-fpk.sh                 FPK 结构自检
patches/
  cloudflare-tunnel/
    01-tunnel-integration.patch unix socket 监听 + SPA 子路径部署
                                + 域名选择器（GET /api/v1/zones）
                                + 对外 API 开关/端口（存储/API/设置页 UI）
                                + CONTRACT.md 同步              [go test 全过]
  nginx-web/
    01-tunnel-integration.patch 左侧面板"Cloudflare Tunnel"菜单 + 图标
                                + /app/nginx-tunnel/tunnel/* 同源反向代理
                                （→ unix socket，SSE 流式透传）  [Linux 编译通过]
    02-appname-prefix.patch     core 内硬编码 /app/nginx-web → /app/nginx-tunnel
    03-appname-token.patch      飞牛授权目录查询 appName 优先取 TRIM_APPNAME
                                （平台标准变量，回退 TRIM_APP_NAME）[build 过]
packaging/fnos/                 合并后的 manifest/config/cmd/ui
.github/workflows/
  build-fpk.yml                 定时/手动/push 触发；内置上游检测+revision bump+构建
```

## 集成架构

```
浏览器 ─ fnOS 网关 ─ app.sock ─ nginx-web-server
                                   │  ├─ 自身 SPA + 管理 API
                                   │  └─ /app/nginx-tunnel/tunnel/*  ── 反向代理 ──► cloudflare-tunnel.sock
cloudflare-tunnel-server（unix socket 常驻；对外 TCP 仅在设置开启时监听）
cloudflared（由 tunnel server 守护）
```

- tunnel SPA 以 `VITE_BASE_PATH=/app/nginx-tunnel/tunnel/` 构建，
  `API_BASE` 从 `import.meta.env.BASE_URL` 推导，子路径下 API/SSE/静态资源全通。
- nginx-web 后端 `tunnel_proxy.go`：strip 前缀转发到 `NGINX_WEB_TUNNEL_SOCKET`
  （`cmd/main` 启动 web server 时注入），`FlushInterval=-1` 保证 SSE 即时推送。
- 对外 API 开关：`settings.json` 的 `externalApiEnabled/externalApiPort`（默认关），
  server 启动时按需开 TCP listener；面板经 socket 可改设置，无自举死结。

## 构建

前置：Go 1.26+、pnpm 11+、Python 3、fnpack **1.3.3**、curl。
正式签名包需要飞牛开发者证书，CI 只产出 unsigned。

```bash
# 用 lock 锁定的源码构建（默认会先应用补丁）
./scripts/build.sh --mode standard x86

# 本地开发：用你改好的两个 checkout，跳过 lock 与补丁
NGINX_WEB_CORE=E:/WorkSpace/08_Nas/nginx-web \
CLOUDFLARE_TUNNEL_SRC=E:/WorkSpace/08_Nas/cloudflare-tunnel \
./scripts/build.sh --mode standard x86
```

产物：`dist/<version>/nginx-tunnel-<version>-<arch>.fpk` + `.sha256`。
`build.sh` **永不安装**到 NAS。

## 自动更新（检测与构建一体）

- `build-fpk.yml` 三种触发：每 6 小时定时（UTC `17 */6 * * *`）、
  push 到 `sources.lock`/`patches`/`packaging/fnos`/`scripts`、
  以及手动 `workflow_dispatch`。
- 构建第一步 `scripts/reconcile-revision.py` 统一处理版本号：
  - 上游**发布新版本**（core `VERSION` / tunnel `fpk/manifest` 变化）→
    更新 commit + version 并 `package.revision +1`；
  - 本仓库 `patches`/`packaging/fnos`/`scripts` 有改动且本次 push
    未改 `sources.lock` → `package.revision +1`；
  - 已自带 `sources.lock` 改动的 push 视为调用方已处理，不重复 +1。
  -  bump 后同一个 run 内 commit + push `sources.lock`（GITHUB_TOKEN
    的 push 不触发新 run，无循环），随后继续构建。
- 上游改动若导致补丁打不上，构建会失败并停止——这是有意为之。
- FPK 版本号 = `<core VERSION>-<revision>`；fnpack 1.3.3 仅接受
  `x.y.z` / `x.y.z-r`（最多 4 段纯整数，每段 ≤6 位）。
- 注意：GitHub 定时调度是 best-effort，高峰时会延迟或跳跑；
  需要立刻出包时用手动 `workflow_dispatch`，不要依赖定时器。

## FnDepot 外部应用源（V2）

本仓库根目录的 [`fnpack.json`](fnpack.json) 是 FnDepot V2 格式的应用源索引：

- 源名 `nginx-tunnel`，作者 `runoober`，分类「系统工具 / 编程开发」。
- CI 构建并发布 GitHub Release 后，`scripts/update-fndepot.py` 自动把新版本
  （下载直链 + 真实 sha256 + size）写入 `fnpack.json` 并 commit 回仓库。
- 飞牛客户端（FnDepot 客户端 ≥ 0.0.7）添加外部源：

  ```
  https://github.com/runoober/nginx-web-tunnel
  ```

  或 `fnpack.json` 的直链即可在线安装 `nginx-tunnel`。

## 当前状态与待办

已完成：骨架、双源锁定、打包骨架、合并生命周期、构建脚本、补丁机制、CI 工作流，
以及两侧全部集成补丁（左侧面板 + 同源代理 + 子路径 API + 对外 API 开关/端口
+ 路由抽屉的域名选择器与 nginx 监听回填）。
验证情况：补丁在干净 checkout 上可干净应用且幂等；tunnel 后端 `go build` +
`go vet` + 全量 `go test` 通过；nginx-web 后端 GOOS=linux 交叉编译通过；
tunnel 前端 `pnpm typecheck` + `VITE_BASE_PATH` 子路径构建通过。

待办（实机验证为主）：
1. 实机验证 fnpack 1.3.3 与合并 manifest、api-scope 下 Unix socket 权限。
2. 实机验证路由抽屉的 nginx 监听选择器与 Cloudflare 域名选择器。
3. `build-fpk.yml` 签名流水线：正式发布需飞牛开发者证书（CI 目前只产出 unsigned）。

所有产出均为 unsigned，需在有证书的构建机签名后才能正式安装。
