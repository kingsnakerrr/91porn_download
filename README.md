# V1.6 通用采集与多引擎下载版（yt-dlp + 直链 MP4 + M3U8）

## 本次更新

- 新增 `collector.py` 采集与多引擎下载模块，Docker 镜像自动安装 `yt-dlp`（配合已有 FFmpeg / FFprobe）。
- **媒体来源新增「yt-dlp 通用解析采集」**：支持配置公开支持站点的播放列表/频道/页面链接（最多 10 行），支持连接测试、首页/多页/热榜/随机采集以及 Cookie 认证异常检测。
- **管理后台新增「手动提交链接下载」**：支持批量粘贴 MP4 直链、M3U8 链接或 yt-dlp 支持的页面链接（单次最多 50 条）直接入队下载，并自动按日期归档、SHA-256 去重与 Telegram 上传。
- **多引擎下载器**：支持自动识别直链 MP4（可选跟随重定向并做内网 SSRF 防护）、FFmpeg 无转码合并 M3U8(HLS) 流、以及 `yt-dlp` 兜底下载与自动补全视频标题；支持自定义 `Referer`、`User-Agent` 及可选同源携带 Cookie。
- **失败单项重试**：媒体记录列表中的失败项可直接点击「重试下载」。
- 修复 `build-installer.py` 在 Windows 下打包 `install.sh` 时的路径分隔符与换行符兼容性问题。

---

# V1.5 M3U8 本地自检版

## 本次更新

- Docker 镜像安装 FFmpeg / FFprobe。
- 管理后台新增「M3U8 下载引擎自检」。生成四秒测试视频，通过容器内部 loopback HTTP 下载 TS 分片，无转码合并 MP4，验证编码、时长及解码后视频 SHA-256，并清理临时文件。
- 合并 V1.4.1 设置保存抢锁的等待修复。仍可能在长时间上传占锁时超时。
- 保留原有配置、数据盘、数据库和 Telegram 权限修复。
- 自检不访问外部网站，不使用 Cookie，不上传文件，不添加任意 URL 下载或网站专用解析能力。

升级前暂停任务并备份数据；上传新版 `install.sh` 到 VPS 后执行 `bash /root/install.sh`（假设上传到 /root）。也可将完整源码更新到自己的仓库，再执行原有远程安装命令。第一次构建包含 FFmpeg，需要访问 Debian 软件源。没有真实 VPS / Docker 联调保证。

---

# V1.4.1 自动发现授权媒体接口

在 V1.4 基础上增加媒体来源模式：自动发现网站声明的 JSON 接口。选择自动模式后，填入授权网站 HTTPS 地址、域名白名单及可选 Cookie，保存并测试。程序仅识别同源 HTML 中明确声明的 `<link rel="alternate" type="application/json" href="...">` 接口，或直接返回 JSON 的地址。接口仍须符合现有 `items`（`id`、`title`、`url`）格式，分页和热榜仍依赖接口实现。不会猜测隐藏接口、跟随重定向或解析普通视频页面。Cookie 不发往跨源地址。未发现唯一接口时会明确报错，不自动下载。无针对 91porn 的适配器，未验证该站兼容性或授权。原手动模式默认保留，原账号、数据及设置无需迁移。

# V1.4 授权媒体来源 Cookie 认证与 Telegram 提醒

在 V1.3.1 基础上升级，保留 Local Bot API 权限修复、多磁盘、数据库和账号配置。

- 在管理后台填写正式授权 HTTPS JSON 清单 URL 和白名单域名；已获得下载及再分发授权时勾选确认。
- Cookie 请求头字段可选，仅适用于该接口要求 Cookie 的场景。填写单行 Cookie 值，留空保留，勾选清除可删除；改换接口域名时须清除或重新填入。请通过 HTTPS 或 SSH 隧道输入。
- Cookie 使用 Fernet 加密存入 SQLite，密钥由既有 SESSION_SECRET 派生；请安全备份 .env 和数据库，切勿上传 GitHub。Cookie 不返回到网页，不发送给媒体下载 URL，不跟随重定向。
- 保存后点击“测试已保存的媒体来源及 Cookie”，只查询第一页 JSON，不下载。支持原有 items/id/title/url 格式和直链 MP4（可使用授权接口提供的短期签名链接）。
- 开启定时登录状态检测，默认间隔 60 分钟（可设 5–1440）。开启 Cookie 认证异常时通知 Telegram 管理员，并配置管理员数字 ID、可用 Bot Token；每位管理员需先私聊机器人 /start。
- 401/403、跳转到疑似登录页面、配置 Cookie 后收到 HTML 而非 JSON，均视作疑似认证异常，不代表一定过期。网络错误、5xx、其他 JSON 格式错误不会触发新的认证提醒。每位管理员每次异常只成功提醒一次，发送失败最早 30 分钟后重试；接口恢复成功后重置。提醒不包含 Cookie、Token 或媒体地址。
- 当前仍仅支持授权 JSON 接口，不含任何特定站点 HTML 解析、登录限制绕过、M3U8 下载或自动续期。媒体下载 URL 不带 Cookie。

## 更新

将本版完整源码上传覆盖仓库（特别是 install.sh），或把 install.sh 上传 VPS 后运行 `bash /root/install.sh`。已有安装保留 .env、数据库与 Telegram 会话。建议停止任务并备份后升级。

# 惹咪之北91影视 · V1.3.1

私有影视管理系统，适用于拥有下载和再分发权利的媒体。此版本使用授权 JSON 清单，不包含 91porn 专用解析器、付费或登录绕过功能，也没有连接该网站验证。首次启动时所有自动采集与上传开关关闭。

## VPS 一键安装 / 升级

需要 Linux、Docker Engine、Docker Compose v2、openssl、curl 和常见 GNU 命令。首次安装将生成随机管理员 `admin` 和观看账号 `viewer` 密码，保留现有安装的 `.env`、数据库和媒体文件。解压源码可执行 `bash install.sh`。

将本项目发布至 GitHub 后，可以直接执行（仓库需公开）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

远程脚本内嵌本版本源码和校验值，默认安装到 `/opt/remi-media`，不需要二次克隆。先查看脚本再执行。私有仓库需要在 VPS 上安装并登录 `gh`，例如：

```bash
bash <(gh api -H 'Accept: application/vnd.github.raw+json' repos/kingsnakerrr/91porn_download/contents/install.sh?ref=main)
```

首次安装可指定媒体磁盘目录：

```bash
REMI_MEDIA_ROOT=/mnt/disk/media bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

已有安装若不在默认目录，指定 `REMI_INSTALL_DIR=/实际/安装目录` 后执行远程脚本。升级前先备份数据库和媒体文件；原 `.env` 中的媒体挂载优先，不会被 `REMI_MEDIA_ROOT` 覆盖。远程脚本只覆盖本项目源码和配置模板，不覆盖 `.env`、`data/` 或媒体目录。源码修改后若要重新发布内嵌安装包，执行 `python3 build-installer.py`。

## Web 访问方式（V1.2）

首次安装默认监听 `0.0.0.0:8091`，允许 IPv4 远程连接；升级时默认保留原 `.env` 的监听设置。明确指定模式可修改旧安装：

```bash
REMI_ACCESS_MODE=public bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

`public`：监听所有 IPv4 接口，HTTP 测试地址 `http://VPS公网IP:8091`。必须检查服务商安全组和防火墙，公网 HTTP 不加密，不建议在公网直接登录。推荐限制访问来源并配置 HTTPS。

`local`：仅监听 127.0.0.1，可通过 SSH 隧道安全访问：

```bash
ssh -N -L 8091:127.0.0.1:8091 root@YOUR_VPS_IP
```

`proxy`：仅监听 127.0.0.1，启用 Secure Cookie；须先配置宿主机 HTTPS 反向代理，将域名 443 端口转发到 `http://127.0.0.1:8091`。本脚本不会自动签发证书、修改 DNS 或占用 80/443。配置完成后通过 `https://你的域名` 登录。后台 `/admin`，播放库 `/library`。

如果公网 IP 可以访问但域名不能，检查浏览器是否强制 HTTPS、DNS A/AAAA 记录以及 CDN 代理端口限制。Cloudflare 普通 HTTP/HTTPS 代理不支持 8091；域名使用标准 HTTPS 443 反向代理即可避免此限制。不要关闭全站 HSTS 来解决单个应用的访问问题。

检查容器和本地 HTTP：

```bash
cd /opt/remi-media
docker compose ps
curl -v --max-time 10 http://127.0.0.1:8091/
```

## 本地存储与日期归档

默认媒体根目录为安装目录下的 `media`。首次安装可通过 `REMI_MEDIA_ROOT` 选择独立磁盘路径。Web 后台 → 本地存储 → 浏览目录：可逐级进入目录、查看 VPS 路径及磁盘剩余空间、返回上一级、选择目录或输入新的子目录。选择后点击保存全部设置，新子目录会自动创建。

V1.2 在安装/升级时自动扫描 `/data`、`/mnt`、`/media`、`/srv` 下受支持的实际数据盘挂载点，并在各磁盘创建专用 `remi-media` 目录。后台浏览目录首先显示磁盘列表、宿主机路径和剩余容量，可切换磁盘并创建子目录。旧 `/media` 挂载及旧文件记录保持不变。新增磁盘先在 VPS 挂载，然后重新运行安装脚本；已登记的磁盘如果未挂载，升级会停止，避免误写系统盘。安装还需要 `python3` 与 `findmnt`（util-linux）。不会将宿主机 `/` 映射到容器。自动识别范围以外的磁盘可先挂载到上述目录之一。升级前备份数据库与配置，避免在任务正在执行时升级。

新下载从开始下载时按配置时区（默认 Asia/Shanghai）自动创建三级目录：

```
media/
  2026/
    12/
      04/
        <source-key>.mp4
```

文件名使用稳定来源哈希避免冲突；网页与频道标题仍取媒体原始标题。已经下载的文件不重新整理或下载，哈希去重可能引用旧目录中的相同文件。定期备份 `data/` 与媒体文件。

## 授权媒体清单

后台填入 HTTPS JSON API 地址和相关域名白名单。API 接收 `page=1`、`sort=latest` 或 `sort=trending`，返回格式见 `example-feed.json`。每个条目须提供稳定的 `id`、`title` 和直接可下载的 MP4 `url`。清单应返回正确的分页和热榜排序；若 API 忽略参数，分页和热榜无法正确工作。随机任务从所配置页数的未记录条目中抽取，不是对全站均匀抽样。仅支持直接 MP4，不支持 HLS、DASH、DRM、网站 HTML 解析、登录源或自动重定向。白名单只能包含可信且授权的域名；管理员不可填入不可信的服务。

## Telegram

创建机器人，并将其加入你有权管理的频道、授予发布消息权限。填写 Bot Token、频道 `@username` 或 `-100...` 数字 ID；开启自动上传。普通 Bot API 单个视频最大 50 MB；如果自行部署 Telegram Local Bot API，可填其地址，单个文件上限 2000 MB（V1.3 支持内置 Local Bot API 或填写已有外部服务地址）。机器人管理员填数字用户 ID，可在私聊使用 `/run` 和 `/status`；启用命令前确认机器人没有被其他轮询程序或 webhook 使用。上传带影片标题；若网络超时或服务端异常造成结果不明确，状态为 unknown，先核对频道再手动标记，避免重复发送。更换频道不会自动重新发送已标记完成的条目。

## 定时与去重

每天按 Asia/Shanghai 04:00 为初始配置，默认关闭，可设首页、分页、热榜、随机。启用后当天已过设定时间会补跑一次。任务串行执行，可手动提交。来源 ID 持久化去重，下载完成后按 SHA-256 文件内容去重；下载、上传各自有状态。失败下载可重试，待上传可手动同步。重复文件不再次上传；初次上传异常需要检查原始记录。

## 维护

```bash
docker compose ps
docker compose logs -f --tail=100
docker compose restart
docker compose down
```

V2 计划支持 Google Drive Shared Drive：建议加入独立的存储接口、远端文件 ID、缓存、Range 播放和凭据管理；当前未实现 Google Drive API，也没有内置 rclone 部署。

## 上传到个人 GitHub 私有仓库

安装 Git 和 GitHub CLI 后在项目目录运行：

```bash
gh auth login
git init -b main
git add .
git commit -m "Initial media manager V1"
gh repo create remi-media --private --source=. --remote=origin --push
```

已有仓库请使用自己的仓库地址，不要覆盖已有文件。之后可使用上方远程一键安装命令。请不要上传密码、Cookie、数据库或视频文件。

## 验证范围

V1 已在本地 Python 环境检查语法、模板、登录/退出、角色权限、CSRF、任务提交与媒体库页面；V1.1 新增目录浏览及归档、安装脚本测试。尚未在真实 VPS 上构建 Docker 镜像，也未使用真实媒体源、机器人或 Google Drive 进行联调。上线前请先用小型授权 MP4 和测试频道验证。

## V1.3 内置 Local Bot API（原始文件上传）

升级会额外部署 `telegram-bot-api` 容器（aiogram 的第三方镜像，运行 Telegram 开源服务），未填写凭据时仅待机，不映射公网端口。Docker 镜像需要可从 Docker Hub 拉取。旧 `.env`、数据库、已登记媒体磁盘和下载记录保留；升级前应备份并停止运行中的任务。

1. 将新版完整源码上传到自己的 GitHub 仓库，或将新版 `install.sh` 上传到 VPS 的 `/root`，执行 `bash /root/install.sh`。
2. 登录管理后台，在 Telegram 设置选“内置 Local Bot API（2000 MB）”，填写 App API ID、App API Hash（空白保留旧值）、本项目独立的 Bot Token、频道及管理员 ID。
3. 上传方式选“原始文件（sendDocument）”，单文件下载上限建议 2000 MB 或以下，保存全部设置。内置 API 地址自动使用 `http://telegram-bot-api:8081`，无需手动填地址。
4. 首次启用点击“切换并测试连接”，先等待本地服务启动。此操作会注销该 Token 的官方 API 会话（Telegram 官方迁移要求），不会改变其他 Token。不要使用正在被其他项目调用的 Token，也不要同时使用同一个机器人轮询。已成功注销但连接测试失败时可再次测试。
5. 测试通过后，打开“下载完成后自动上传 Telegram”，保存。普通官方 API 50 MB，本地 API 2000 MB；sendDocument 上传文件原始字节、标题在说明中，频道内以文件形式显示。sendVideo 为视频播放器显示方式。媒体仍须有下载和再分发授权，并配置有效 JSON 清单。
6. 如果要返回官方 API，先在后台确认关闭本地会话；操作会删除机器人 webhook、关闭本地会话、暂停自动上传与命令。Telegram 可能限制刚启动的本地实例关闭及刚注销后重新登入云端（至少 10 分钟），失败时请等待再试。切换后再次测试、按需启用自动上传。

本地服务状态：`docker compose ps`；诊断：`docker compose logs --tail=30 telegram-bot-api`。API Hash 保存在受限服务器配置与数据库内，不应上传 GitHub；`local-bot-config/` 已排除。不要将后台公网 HTTP 用于输入凭据，建议配置 HTTPS 或 SSH 隧道。

GitHub 一键安装/升级（仅在你上传新版 install.sh 后生效）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

## V1.3.1 修复：Local Bot API 数据卷权限

- 升级时停止本地 API 服务，先初始化实际 Docker 数据卷的所有权和权限，再启动服务。
- 禁止镜像默认目录复制到数据卷；保留原有数据卷、Bot Token、账号及媒体设置。
- 启动脚本检查工作目录及临时目录可写性，安装后再次检查实际受限容器中的工作目录。
- 不开放 API 公网端口，不增加常驻容器权限。
- 已验证的现场修复是将卷设为 0:0、700 并创建标记文件；新版自动流程需在真实 Docker 环境验证。
- 如果之前已连接成功，升级后使用“测试已保存配置”，无需重复迁移。
