# 惹咪之北91影视 · V1.1

私有影视管理系统，适用于拥有下载和再分发权利的媒体。此版本使用授权 JSON 清单，不包含 91porn 专用解析器、付费或登录绕过功能，也没有连接该网站验证。首次启动时所有自动采集与上传开关关闭。

## VPS 一键安装 / 升级

需要 Linux、Docker Engine、Docker Compose v2、openssl、curl 和常见 GNU 命令。首次安装将生成随机管理员 `admin` 和观看账号 `viewer` 密码，保留现有安装的 `.env`、数据库和媒体文件。解压源码可执行 `bash install.sh`。

### 1. 首次安装 Docker（Debian / Ubuntu）

在全新测试 VPS 上，以 root 执行以下命令；已有 Docker 的服务器请勿重复运行安装脚本。生产环境建议使用 [Docker 官方软件仓库安装指南](https://docs.docker.com/engine/install/)。

```bash
apt-get update
apt-get install -y curl ca-certificates openssl
curl -fsSL https://get.docker.com -o get-docker.sh
# Review the downloaded script before running it.
sh get-docker.sh
systemctl enable --now docker
docker --version
docker compose version
docker info
```

如果 Docker 已安装但 `docker compose version` 报错，且已配置 Docker 官方 apt 软件源，可执行 `apt-get install -y docker-compose-plugin`。若 `docker info` 报错，检查 Docker 服务及 VPS 是否支持容器运行。

### 2. 一键安装 / 升级

确认 Docker 和 Compose 均可用后，公开仓库可使用：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

远程脚本内嵌本版本源码和校验值，默认安装到 `/opt/remi-media`，不需要二次克隆。建议先下载、检查再执行，这种方式也能避免脚本提前退出导致 curl 管道报错：

```bash
curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh -o remi-install.sh
# Review remi-install.sh before execution.
bash remi-install.sh
```

### 常见安装报错

- `Install Docker Engine and Docker Compose v2 first.`：缺少 Docker 或 Compose v2，请完成第 1 步。
- `curl: (23) Failure writing output to destination`：在上述错误之后出现时，通常是脚本提前退出，curl 无法继续写入。请使用先下载再执行的方式排查。

私有仓库需要在 VPS 上安装并登录 `gh`，例如：

```bash
bash <(gh api -H 'Accept: application/vnd.github.raw+json' 'repos/kingsnakerrr/91porn_download/contents/install.sh?ref=main')
```

首次安装可指定媒体磁盘目录：

```bash
REMI_MEDIA_ROOT=/mnt/disk/media bash <(curl -fsSL https://raw.githubusercontent.com/kingsnakerrr/91porn_download/main/install.sh)
```

已有安装若不在默认目录，指定 `REMI_INSTALL_DIR=/实际/安装目录` 后执行远程脚本。升级前先备份数据库和媒体文件；原 `.env` 中的媒体挂载优先，不会被 `REMI_MEDIA_ROOT` 覆盖。远程脚本只覆盖本项目源码和配置模板，不覆盖 `.env`、`data/` 或媒体目录。源码修改后若要重新发布内嵌安装包，执行 `python3 build-installer.py`。

默认只监听 VPS 的 127.0.0.1:8091。推荐从本机建立 SSH 隧道：

```bash
ssh -N -L 8091:127.0.0.1:8091 root@YOUR_VPS_IP
```

然后打开 http://127.0.0.1:8091。后台 `/admin`，播放库 `/library`。两个入口均需登录，管理员可以访问播放库。若使用域名，配置 HTTPS 反代后将 `.env` 的 `COOKIE_SECURE=1`，再执行 `docker compose up -d`。不建议通过明文公网 HTTP 登录。反代应设置合理的请求体/超时限制，应用默认使用单个 worker。

## 本地存储与日期归档

默认媒体根目录为安装目录下的 `media`。首次安装可通过 `REMI_MEDIA_ROOT` 选择独立磁盘路径。Web 后台 → 本地存储 → 浏览目录：可逐级进入目录、查看 VPS 路径及磁盘剩余空间、返回上一级、选择目录或输入新的子目录。选择后点击保存全部设置，新子目录会自动创建。

为避免 Web 后台获得 VPS 整个根文件系统的访问权限，目录浏览仅限 Docker 已挂载的媒体根目录（容器 `/media`），禁止越界、符号链接及普通观看账号访问。若要更换根磁盘，需在 VPS 端修改 `.env` 中 `MEDIA_DIR`，自行迁移或保留原有相对路径并执行 `docker compose up -d`；切勿挂载系统根目录。仅切换同一挂载内的子目录时，不需要重启，旧媒体记录保持原路径。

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

## GitHub 项目仓库

本项目地址：https://github.com/kingsnakerrr/91porn_download 。更新源码前先备份，避免覆盖已有文件；请不要上传密码、Cookie、数据库或视频文件。

## 验证范围

V1 已在本地 Python 环境检查语法、模板、登录/退出、角色权限、CSRF、任务提交与媒体库页面；V1.1 新增目录浏览及归档、安装脚本测试。尚未在真实 VPS 上构建 Docker 镜像，也未使用真实媒体源、机器人或 Google Drive 进行联调。上线前请先用小型授权 MP4 和测试频道验证。
