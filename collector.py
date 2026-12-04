"""Collection (yt-dlp) and multi-engine media downloader (Direct MP4 / FFmpeg HLS / yt-dlp)."""
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import time

import httpx

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/134.0.0.0 Safari/537.36'
)

DIRECT_VIDEO_TYPES = {
    'video/mp4',
    'application/octet-stream',
    'video/quicktime',
    'video/x-m4v',
}

HLS_CONTENT_TYPES = {
    'application/vnd.apple.mpegurl',
    'application/x-mpegurl',
    'audio/mpegurl',
    'audio/x-mpegurl',
}


class CollectorAuthError(ValueError):
    """Raised when the upstream source indicates authentication / cookie failure."""


def _host_matches(hostname, allowed_hosts):
    hostname = (hostname or '').lower().strip('.')
    if not hostname:
        return False
    for rule in allowed_hosts:
        rule = rule.strip().lower().lstrip('*.')
        if not rule:
            continue
        if hostname == rule or hostname.endswith('.' + rule):
            return True
    return False


def _is_blocked_ip(ip_str):
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_media_url(url, s, allow_empty_whitelist=False):
    """Validate URL scheme, optional whitelist (with subdomain support), and basic SSRF safety."""
    u = urlsplit(url.strip())
    if u.scheme not in ('https', 'http'):
        raise ValueError('媒体地址必须为 http 或 https 链接')
    if not u.hostname or u.username or u.password:
        raise ValueError('媒体地址格式无效')
    host = u.hostname.lower()
    if host in ('localhost', 'telegram-bot-api') or host.endswith('.local') or host.endswith('.internal'):
        raise ValueError('禁止访问本地或内网地址')
    # Check literal IP addresses immediately.
    try:
        ipaddress.ip_address(host)
        if _is_blocked_ip(host):
            raise ValueError('禁止访问内网或保留 IP 地址')
    except ValueError as exc:
        if '禁止访问' in str(exc):
            raise
    allowed = [x.strip().lower() for x in s.get('allowed_hosts', '').split(',') if x.strip()]
    if allowed:
        if u.scheme != 'https' and s.get('source_mode') != 'ytdlp':
            raise ValueError('媒体源必须是 HTTPS 白名单域名')
        if not _host_matches(host, allowed):
            raise ValueError(f'域名 {host} 不在授权白名单中')
    elif not allow_empty_whitelist:
        raise ValueError('请先填写授权域名白名单，或切换为 yt-dlp 采集模式')
    return url.strip()


def validate_public_resolution(url):
    """Ensure hostname does not resolve to private/loopback IP addresses."""
    host = (urlsplit(url).hostname or '').lower()
    if not host:
        raise ValueError('无效主机名')
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        addr = info[4][0]
        if _is_blocked_ip(addr):
            raise ValueError('目标地址解析到内网 IP，已拒绝连接')


def is_hls_url(url):
    path = urlsplit(url).path.lower()
    return path.endswith('.m3u8') or '.m3u8?' in url.lower() or '/hls/' in path and 'm3u8' in url.lower()


def build_download_headers(s, url, cookie_provider=None):
    """Build HTTP headers (User-Agent, Referer, optional same-origin Cookie)."""
    headers = {'User-Agent': s.get('download_ua', '').strip() or DEFAULT_UA}
    referer = s.get('download_referer', '').strip()
    if referer:
        headers['Referer'] = referer
    if s.get('download_send_cookie') == '1' and cookie_provider:
        headers.update(cookie_provider(s, url))
    return headers


class _YdlLogger:
    def __init__(self):
        self.errors = []

    def debug(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        if msg:
            self.errors.append(str(msg).strip())


def _ydl_base_opts(s, url, cookie_provider=None, logger=None):
    if yt_dlp is None:
        raise ValueError('yt-dlp 未安装，请重新构建镜像或安装 yt-dlp')
    headers = build_download_headers(s, url, cookie_provider)
    opts = {
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'socket_timeout': 30,
        'retries': 3,
        'fragment_retries': 5,
        'http_headers': headers,
    }
    if logger is not None:
        opts['logger'] = logger
    return opts


def _classify_ytdlp_error(exc):
    msg = str(exc)
    low = msg.lower()
    if any(k in low for k in ('http error 401', 'http error 403', 'sign in', 'login required', 'cookies', 'authentication')):
        return CollectorAuthError('媒体来源认证失败或需要有效 Cookie：' + msg[:180])
    return ValueError('yt-dlp 解析失败：' + msg[:200])


def fetch_ytdlp_items(s, mode, n, cookie_provider=None):
    """Extract media entries from feed_url using yt-dlp without downloading."""
    if s.get('authorized') != '1' or not s.get('feed_url', '').strip():
        raise ValueError('请先配置拥有下载和再分发授权的媒体来源')
    raw_urls = [line.strip() for line in s['feed_url'].splitlines() if line.strip()]
    if not raw_urls:
        raise ValueError('请先填写媒体来源地址')

    per_source_limit = (
        int(s.get('count', '10'))
        if mode == 'home'
        else min(int(n), 100) * max(1, int(s.get('count', '10')))
        if mode == 'pages'
        else max(int(n) * 3, int(s.get('pages', '3')) * int(s.get('count', '10')))
    )
    per_source_limit = max(1, min(per_source_limit, 200))

    items = []
    for raw_url in raw_urls[:10]:
        url = validate_media_url(raw_url, s, allow_empty_whitelist=True)
        validate_public_resolution(url)
        logger = _YdlLogger()
        opts = _ydl_base_opts(s, url, cookie_provider, logger=logger)
        opts.update({
            'extract_flat': 'in_playlist',
            'playlistend': per_source_limit,
            'ignoreerrors': False,
            'skip_download': True,
        })
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            raise _classify_ytdlp_error(exc) from exc
        if not info:
            detail = logger.errors[-1] if logger.errors else '该地址不支持 yt-dlp 列表解析，请尝试切换为「通用网页列表采集」模式'
            raise ValueError('yt-dlp 未解析到媒体：' + detail[:180])

        entries = info.get('entries')
        if entries is None:
            entries = [info]
        for entry in entries:
            if not entry or not isinstance(entry, dict):
                continue
            target_url = (entry.get('webpage_url') or entry.get('url') or '').strip()
            if not target_url:
                continue
            if not target_url.startswith(('http://', 'https://')):
                target_url = urljoin(url, target_url)
            entry_id = str(entry.get('id') or '').strip()
            if not entry_id:
                entry_id = hashlib.sha256(target_url.encode()).hexdigest()[:24]
            title = str(entry.get('title') or entry_id).strip()[:500]
            items.append({'id': entry_id, 'title': title, 'url': target_url, 'source_root': url})
            if len(items) >= 500:
                break
    return items


class _AnchorParser:
    """Lightweight HTML link & media extractor using stdlib html.parser."""
    def __init__(self):
        from html.parser import HTMLParser

        class _P(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.anchors = []
                self.media_srcs = []
                self.title = ''
                self._in_a = False
                self._cur_href = ''
                self._cur_title = ''
                self._cur_text = []
                self._in_title = False
                self._title_parts = []

            def handle_starttag(self, tag, attrs):
                a = dict(attrs)
                if tag == 'a' and a.get('href'):
                    self._in_a = True
                    self._cur_href = a['href'].strip()
                    self._cur_title = (a.get('title') or '').strip()
                    self._cur_text = []
                elif tag == 'img' and self._in_a and not self._cur_title:
                    alt = (a.get('alt') or a.get('title') or '').strip()
                    if alt:
                        self._cur_title = alt
                elif tag in ('video', 'source') and a.get('src'):
                    self.media_srcs.append(a['src'].strip())
                elif tag == 'title':
                    self._in_title = True

            def handle_data(self, data):
                if self._in_a:
                    self._cur_text.append(data)
                if self._in_title:
                    self._title_parts.append(data)

            def handle_endtag(self, tag):
                if tag == 'a' and self._in_a:
                    text = ' '.join(''.join(self._cur_text).split()).strip()
                    label = self._cur_title or text
                    self.anchors.append((self._cur_href, label))
                    self._in_a = False
                    self._cur_href = ''
                    self._cur_title = ''
                    self._cur_text = []
                elif tag == 'title' and self._in_title:
                    self.title = ' '.join(''.join(self._title_parts).split()).strip()
                    self._in_title = False

        self._p = _P()

    def parse(self, html_text):
        self._p.feed(html_text)
        return self._p.anchors, self._p.media_srcs, self._p.title


def _match_link_pattern(url, pattern):
    if not pattern:
        return True
    try:
        return re.search(pattern, url, re.IGNORECASE) is not None
    except re.error:
        return pattern.lower() in url.lower()


def _page_url_for(template_url, page):
    if '{page}' in template_url:
        return template_url.replace('{page}', str(page))
    if page <= 1:
        return template_url
    sep = '&' if '?' in template_url else '?'
    return f'{template_url}{sep}page={page}'


def _fetch_html_document(client, url, s, cookie_provider=None):
    headers = build_download_headers(s, url, cookie_provider)
    # For list/detail HTML fetches, always include same-origin cookie if configured.
    if cookie_provider:
        headers.update(cookie_provider(s, url))
    r = client.get(url, headers=headers)
    if r.status_code in (401, 403):
        raise CollectorAuthError(f'网页请求 HTTP {r.status_code}：需要有效 Cookie 或站点拒绝访问')
    if 300 <= r.status_code < 400:
        loc = r.headers.get('location', '').lower()
        if any(x in loc for x in ('login', 'signin', 'sign-in', 'auth')):
            raise CollectorAuthError('网页跳转到登录页面，Cookie 可能失效')
    r.raise_for_status()
    text = r.text
    low = text[:4000].lower()
    if any(k in low for k in ('cf-turnstile', 'just a moment...', 'attention required! | cloudflare', 'g-recaptcha', 'h-captcha')):
        raise ValueError('目标网页触发了人机验证/反爬拦截，无法自动采集')
    return text, str(r.url)


def extract_media_from_html(html_text, page_url):
    """Extract direct .m3u8 / .mp4 media URLs and page title from a video detail page."""
    _, media_srcs, page_title = _AnchorParser().parse(html_text)
    candidates = []
    for src in media_srcs:
        if src and not src.startswith(('data:', 'blob:', 'javascript:')):
            candidates.append(urljoin(page_url, src))
    # Also scan explicit https://...m3u8 or .mp4 URLs embedded in player config/scripts.
    for m in re.finditer(r'''https?://[^\s"'<>\\]+?\.(?:m3u8|mp4)(?:\?[^\s"'<>\\]*)?''', html_text, re.IGNORECASE):
        u = m.group(0).replace('\\/', '/')
        if u not in candidates:
            candidates.append(u)
    # Prefer m3u8 or mp4 candidates.
    m3u8_first = [u for u in candidates if is_hls_url(u)]
    mp4_next = [u for u in candidates if u not in m3u8_first and '.mp4' in urlsplit(u).path.lower()]
    rest = [u for u in candidates if u not in m3u8_first and u not in mp4_next]
    ordered = m3u8_first + mp4_next + rest
    return (ordered[0] if ordered else None), page_title


def fetch_html_items(s, mode, n, cookie_provider=None):
    """Collect video links and titles from an HTML list page (with optional {page} & regex filter)."""
    if s.get('authorized') != '1' or not s.get('feed_url', '').strip():
        raise ValueError('请先配置拥有下载和再分发授权的媒体来源')
    raw_urls = [line.strip() for line in s['feed_url'].splitlines() if line.strip()]
    if not raw_urls:
        raise ValueError('请先填写媒体来源地址')
    pattern = s.get('html_link_pattern', '').strip()
    pages = 1 if mode in ('home', 'trending') else min(int(n), 100) if mode == 'pages' else int(s.get('pages', '3'))
    follow = s.get('download_follow_redirects', '1') == '1'

    items = []
    seen_urls = set()
    with httpx.Client(timeout=30, follow_redirects=follow, max_redirects=5, trust_env=False) as client:
        for base_template in raw_urls[:5]:
            for page in range(1, pages + 1):
                page_url = _page_url_for(base_template, page)
                validate_media_url(page_url, s, allow_empty_whitelist=True)
                validate_public_resolution(page_url)
                html_text, final_url = _fetch_html_document(client, page_url, s, cookie_provider)
                anchors, media_srcs, page_title = _AnchorParser().parse(html_text)
                page_added = 0

                # Collect matching anchor links
                for href, label in anchors:
                    if not href or href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
                        continue
                    abs_url = urljoin(final_url, href).split('#')[0]
                    if not abs_url.startswith(('http://', 'https://')) or abs_url in seen_urls:
                        continue
                    if pattern:
                        if not _match_link_pattern(abs_url, pattern):
                            continue
                    else:
                        # Heuristic for common video detail/stream links when no pattern is specified
                        low = abs_url.lower()
                        if not any(k in low for k in ('video', 'watch', 'play', 'viewkey', 'v.php', '.mp4', '.m3u8', '/v/', '/av/', '/vod/')):
                            continue
                    seen_urls.add(abs_url)
                    title = (label or '').strip()
                    if not title or len(title) < 2:
                        title = abs_url
                    entry_id = hashlib.sha256(abs_url.encode()).hexdigest()[:24]
                    items.append({'id': entry_id, 'title': title[:500], 'url': abs_url, 'source_root': base_template})
                    page_added += 1
                    if len(items) >= 500:
                        return items

                # Also collect direct <video>/<source> if present on the page itself
                if not items and media_srcs:
                    for src in media_srcs:
                        abs_url = urljoin(final_url, src)
                        if abs_url.startswith(('http://', 'https://')) and abs_url not in seen_urls:
                            seen_urls.add(abs_url)
                            entry_id = hashlib.sha256(abs_url.encode()).hexdigest()[:24]
                            items.append({'id': entry_id, 'title': (page_title or abs_url)[:500], 'url': abs_url, 'source_root': base_template})
                            page_added += 1
                if page_added == 0:
                    break
    return items


def check_html_source(s, cookie_provider=None):
    """Test HTML list page collection and return a concise summary."""
    items = fetch_html_items(s, 'home', 5, cookie_provider=cookie_provider)
    if not items:
        raise ValueError('网页可访问，但未匹配到视频链接；请填写「详情页链接匹配规则」（如 view_video 或 /video/）')
    first_title = items[0]['title'][:60]
    return f'网页采集测试成功：第 1 页匹配到 {len(items)} 条链接，首条「{first_title}」（未下载）'


def check_ytdlp_source(s, cookie_provider=None):
    """Test yt-dlp source connectivity and return summary message."""
    items = fetch_ytdlp_items(s, 'home', 5, cookie_provider=cookie_provider)
    if not items:
        raise ValueError('yt-dlp 解析成功但未发现可用视频条目')
    first_title = items[0]['title'][:60]
    return f'yt-dlp 采集测试成功：发现 {len(items)} 条媒体，首条「{first_title}」（未下载）'


def _ffmpeg_headers_arg(headers):
    lines = []
    for k, v in headers.items():
        clean_k = str(k).replace('\r', '').replace('\n', '').strip()
        clean_v = str(v).replace('\r', '').replace('\n', '').strip()
        if clean_k and clean_v:
            lines.append(f'{clean_k}: {clean_v}')
    return '\r\n'.join(lines) + '\r\n' if lines else ''


def _probe_mp4_valid(path):
    """Verify MP4 header and optionally run ffprobe if available."""
    if not path.is_file() or path.stat().st_size < 12:
        raise ValueError('下载文件为空或无效')
    with path.open('rb') as f:
        head = f.read(12)
    if head[4:8] != b'ftyp':
        raise ValueError('非标准 MP4 文件')
    if shutil.which('ffprobe'):
        res = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'json', str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
        )
        if res.returncode != 0:
            raise ValueError('FFprobe 校验失败，视频文件可能损坏')


def _file_sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _download_hls_ffmpeg(url, temp_mp4, headers, lim, free, dest_dir, stop_event):
    if not shutil.which('ffmpeg'):
        raise ValueError('FFmpeg 不可用，无法下载 M3U8')
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-y']
    hdr_str = _ffmpeg_headers_arg(headers)
    if hdr_str:
        cmd.extend(['-headers', hdr_str])
    cmd.extend([
        '-rw_timeout', '30000000',
        '-reconnect', '1',
        '-reconnect_streamed', '1',
        '-reconnect_delay_max', '5',
        '-i', url,
        '-map', '0:v:0',
        '-map', '0:a:0?',
        '-c', 'copy',
        '-bsf:a', 'aac_adtstoasc',
        '-movflags', '+faststart',
        str(temp_mp4),
    ])
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        while proc.poll() is None:
            if stop_event and stop_event.is_set():
                proc.terminate()
                raise ValueError('服务停止，下载中断')
            if temp_mp4.exists():
                size = temp_mp4.stat().st_size
                if size > lim:
                    proc.terminate()
                    raise ValueError('超出下载大小限制')
            if shutil.disk_usage(dest_dir).free < free:
                proc.terminate()
                raise ValueError('磁盘剩余空间不足')
            time.sleep(0.5)
        stderr_out = (proc.stderr.read() or b'').decode('utf-8', errors='replace').strip()
        if proc.returncode != 0:
            # Retry once without aac_adtstoasc in case audio is not ADTS AAC or missing.
            cmd_fallback = [c for c in cmd if c not in ('-bsf:a', 'aac_adtstoasc')]
            temp_mp4.unlink(missing_ok=True)
            proc2 = subprocess.Popen(cmd_fallback, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            try:
                while proc2.poll() is None:
                    if stop_event and stop_event.is_set():
                        proc2.terminate()
                        raise ValueError('服务停止，下载中断')
                    if temp_mp4.exists() and temp_mp4.stat().st_size > lim:
                        proc2.terminate()
                        raise ValueError('超出下载大小限制')
                    if shutil.disk_usage(dest_dir).free < free:
                        proc2.terminate()
                        raise ValueError('磁盘剩余空间不足')
                    time.sleep(0.5)
                stderr2 = (proc2.stderr.read() or b'').decode('utf-8', errors='replace').strip()
                if proc2.returncode != 0:
                    detail = (stderr2 or stderr_out).splitlines()[-1] if (stderr2 or stderr_out) else 'FFmpeg 退出异常'
                    raise ValueError('M3U8 下载合并失败：' + detail[:180])
            finally:
                if proc2.poll() is None:
                    proc2.kill()
    finally:
        if proc.poll() is None:
            proc.kill()
    _probe_mp4_valid(temp_mp4)
    return _file_sha256(temp_mp4)


def _download_direct(url, temp_part, headers, s, lim, free, dest_dir, stop_event):
    """Stream-download a direct MP4. Returns (sha256, None) or (None, 'hls') if response is M3U8."""
    follow = s.get('download_follow_redirects', '1') == '1'
    allow_empty = s.get('source_mode') == 'ytdlp' or s.get('download_engine', 'auto') in ('auto', 'ytdlp')

    def _on_redirect(response):
        if 300 <= response.status_code < 400 and response.headers.get('location'):
            next_url = urljoin(str(response.url), response.headers['location'])
            validate_media_url(next_url, s, allow_empty_whitelist=allow_empty)
            validate_public_resolution(next_url)

    h = hashlib.sha256()
    total = 0
    with httpx.Client(
        timeout=httpx.Timeout(60, connect=15),
        follow_redirects=follow,
        max_redirects=5,
        trust_env=False,
        event_hooks={'response': [_on_redirect]} if follow else None,
    ) as client:
        with client.stream('GET', url, headers=headers) as r:
            r.raise_for_status()
            typ = r.headers.get('content-type', '').split(';')[0].strip().lower()
            if typ in HLS_CONTENT_TYPES:
                return None, 'hls'
            if typ and typ not in DIRECT_VIDEO_TYPES:
                if 'text/html' in typ:
                    return None, 'html'
                raise ValueError(f'不支持的直链媒体类型：{typ}')
            cl = int(r.headers.get('content-length', '0') or '0')
            if cl > lim:
                raise ValueError('超出下载大小限制')
            first_chunk = True
            with temp_part.open('wb') as f:
                for chunk in r.iter_bytes(1024 * 1024):
                    if stop_event and stop_event.is_set():
                        raise ValueError('服务停止，下载中断')
                    if first_chunk:
                        first_chunk = False
                        if chunk.lstrip()[:7] == b'#EXTM3U':
                            return None, 'hls'
                    total += len(chunk)
                    if total > lim or shutil.disk_usage(dest_dir).free - len(chunk) < free:
                        raise ValueError('文件超限或磁盘剩余不足')
                    h.update(chunk)
                    f.write(chunk)
    if total < 12:
        raise ValueError('文件为空或无效')
    with temp_part.open('rb') as f:
        if f.read(12)[4:8] != b'ftyp':
            raise ValueError('非标准 MP4 文件')
    return h.hexdigest(), None


def _download_ytdlp(url, dest_dir, source_key, s, lim, free, cookie_provider, stop_event):
    """Download media via yt-dlp and ensure final file is MP4. Returns (temp_path, sha256, resolved_title)."""
    opts = _ydl_base_opts(s, url, cookie_provider)
    prefix = f'{source_key}.ytdlp'
    outtmpl = str(dest_dir / f'{prefix}.%(ext)s')

    def _hook(d):
        if stop_event and stop_event.is_set():
            raise ValueError('服务停止，下载中断')
        downloaded = d.get('downloaded_bytes') or 0
        if downloaded > lim:
            raise ValueError('超出下载大小限制')
        if shutil.disk_usage(dest_dir).free < free:
            raise ValueError('磁盘剩余空间不足')

    opts.update({
        'format': 'bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b',
        'merge_output_format': 'mp4',
        'outtmpl': outtmpl,
        'noplaylist': True,
        'max_filesize': lim,
        'progress_hooks': [_hook],
    })
    resolved_title = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if isinstance(info, dict) and info.get('title'):
                resolved_title = str(info['title']).strip()[:500]
    except Exception as exc:
        raise _classify_ytdlp_error(exc) from exc

    # Locate downloaded output file
    candidates = [p for p in dest_dir.glob(f'{prefix}.*') if p.is_file() and not p.name.endswith('.part')]
    if not candidates:
        raise ValueError('yt-dlp 未生成输出文件')
    mp4_file = next((p for p in candidates if p.suffix.lower() == '.mp4'), None)
    chosen = mp4_file or candidates[0]
    if chosen.stat().st_size > lim:
        chosen.unlink(missing_ok=True)
        raise ValueError('超出下载大小限制')

    if chosen.suffix.lower() != '.mp4':
        remuxed = dest_dir / f'{source_key}.remux.mp4'
        if not shutil.which('ffmpeg'):
            raise ValueError('下载格式非 MP4 且 FFmpeg 不可用')
        res = subprocess.run(
            ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(chosen), '-c', 'copy', '-movflags', '+faststart', str(remuxed)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
        )
        chosen.unlink(missing_ok=True)
        if res.returncode != 0:
            remuxed.unlink(missing_ok=True)
            raise ValueError('FFmpeg 封装 MP4 失败')
        chosen = remuxed

    _probe_mp4_valid(chosen)
    digest = _file_sha256(chosen)
    return chosen, digest, resolved_title


def download_media(row, s, dest_dir, cookie_provider=None, stop_event=None):
    """
    Download a media row into dest_dir using the configured engine.
    Returns (temp_file_path, sha256_hex, optional_resolved_title).
    Caller is responsible for deduplication and moving temp_file_path to final path.
    """
    engine = s.get('download_engine', 'auto')
    allow_empty = s.get('source_mode') == 'ytdlp' or engine in ('auto', 'ytdlp')
    url = validate_media_url(row['url'], s, allow_empty_whitelist=allow_empty)
    validate_public_resolution(url)
    lim = int(s['max_mb']) * 1024 ** 2
    free = int(s['min_free_mb']) * 1024 ** 2
    headers = build_download_headers(s, url, cookie_provider)

    temp_part = dest_dir / (row['source_key'] + '.part')
    temp_mp4 = dest_dir / (row['source_key'] + '.hls.mp4')

    def _cleanup():
        temp_part.unlink(missing_ok=True)
        temp_mp4.unlink(missing_ok=True)
        for p in dest_dir.glob(f"{row['source_key']}.ytdlp.*"):
            p.unlink(missing_ok=True)
        (dest_dir / f"{row['source_key']}.remux.mp4").unlink(missing_ok=True)

    try:
        if engine == 'direct':
            digest, hint = _download_direct(url, temp_part, headers, s, lim, free, dest_dir, stop_event)
            if hint:
                raise ValueError('当前仅允许直链 MP4，检测到非 MP4 响应')
            return temp_part, digest, None

        if engine == 'hls':
            digest = _download_hls_ffmpeg(url, temp_mp4, headers, lim, free, dest_dir, stop_event)
            return temp_mp4, digest, None

        if engine == 'ytdlp':
            return _download_ytdlp(url, dest_dir, row['source_key'], s, lim, free, cookie_provider, stop_event)

        # engine == 'auto':
        if is_hls_url(url):
            try:
                digest = _download_hls_ffmpeg(url, temp_mp4, headers, lim, free, dest_dir, stop_event)
                return temp_mp4, digest, None
            except Exception:
                temp_mp4.unlink(missing_ok=True)
                if yt_dlp is not None:
                    return _download_ytdlp(url, dest_dir, row['source_key'], s, lim, free, cookie_provider, stop_event)
                raise

        try:
            digest, hint = _download_direct(url, temp_part, headers, s, lim, free, dest_dir, stop_event)
            if hint == 'hls':
                temp_part.unlink(missing_ok=True)
                digest = _download_hls_ffmpeg(url, temp_mp4, headers, lim, free, dest_dir, stop_event)
                return temp_mp4, digest, None
            if hint == 'html':
                temp_part.unlink(missing_ok=True)
                follow = s.get('download_follow_redirects', '1') == '1'
                try:
                    with httpx.Client(timeout=30, follow_redirects=follow, max_redirects=5, trust_env=False) as client:
                        html_text, final_page_url = _fetch_html_document(client, url, s, cookie_provider)
                    media_url, page_title = extract_media_from_html(html_text, final_page_url)
                    if media_url:
                        media_url = validate_media_url(media_url, s, allow_empty_whitelist=True)
                        validate_public_resolution(media_url)
                        media_headers = build_download_headers(s, media_url, cookie_provider)
                        if 'Referer' not in media_headers:
                            media_headers['Referer'] = final_page_url
                        if is_hls_url(media_url):
                            digest = _download_hls_ffmpeg(media_url, temp_mp4, media_headers, lim, free, dest_dir, stop_event)
                            return temp_mp4, digest, (page_title or None)
                        digest, sub_hint = _download_direct(media_url, temp_part, media_headers, s, lim, free, dest_dir, stop_event)
                        if sub_hint == 'hls':
                            temp_part.unlink(missing_ok=True)
                            digest = _download_hls_ffmpeg(media_url, temp_mp4, media_headers, lim, free, dest_dir, stop_event)
                            return temp_mp4, digest, (page_title or None)
                        if not sub_hint:
                            return temp_part, digest, (page_title or None)
                except CollectorAuthError:
                    raise
                except Exception:
                    temp_part.unlink(missing_ok=True)
                    temp_mp4.unlink(missing_ok=True)
                return _download_ytdlp(url, dest_dir, row['source_key'], s, lim, free, cookie_provider, stop_event)
            return temp_part, digest, None
        except Exception as direct_exc:
            temp_part.unlink(missing_ok=True)
            if yt_dlp is not None and '超出下载大小限制' not in str(direct_exc) and '磁盘剩余' not in str(direct_exc) and '服务停止' not in str(direct_exc):
                return _download_ytdlp(url, dest_dir, row['source_key'], s, lim, free, cookie_provider, stop_event)
            raise
    except Exception:
        _cleanup()
        raise
