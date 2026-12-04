# 惹咪之北91影视 · V1.2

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

创建机器人，并将其加入你有权管理的频道、授予发布消息权限。填写 Bot Token、频道 `@username` 或 `-100...` 数字 ID；开启自动上传。普通 Bot API 单个视频最大 50 MB；如果自行部署 Telegram Local Bot API，可填其地址，单个文件上限 2000 MB（此项目不包含 Local Bot API 部署）。机器人管理员填数字用户 ID，可在私聊使用 `/run` 和 `/status`；启用命令前确认机器人没有被其他轮询程序或 webhook 使用。上传带影片标题；若网络超时或服务端异常造成结果不明确，状态为 unknown，先核对频道再手动标记，避免重复发送。更换频道不会自动重新发送已标记完成的条目。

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
