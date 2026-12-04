import base64
from cryptography.fernet import Fernet, InvalidToken
from hls_selftest import run_selftest
from collector import (
    CollectorAuthError,
    check_html_source,
    check_ytdlp_source,
    download_media,
    fetch_html_items,
    fetch_ytdlp_items,
    validate_media_url,
)
import os, sqlite3, secrets, hashlib, hmac, json, time, threading, random, shutil, logging, re, socket
from starlette.concurrency import run_in_threadpool
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager, contextmanager
from urllib.parse import parse_qs, urlsplit, urljoin
from html.parser import HTMLParser
import httpx
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT=Path(os.environ.get('DATA_DIR','/data')); ROOT.mkdir(parents=True, exist_ok=True)
BASE=Path(__file__).parent
DB=ROOT/'media.sqlite3'
MEDIA_ROOT=Path('/media')
HOST_MEDIA_ROOT=os.environ.get('HOST_MEDIA_ROOT','/media')
STORAGE_ROOTS={str(MEDIA_ROOT):HOST_MEDIA_ROOT, **json.loads(os.environ.get('EXTRA_MEDIA_ROOTS','{}'))}
SECRET=os.environ.get('SESSION_SECRET','')
if len(SECRET)<32: raise RuntimeError('Set SESSION_SECRET with at least 32 characters')
ENV=Environment(loader=FileSystemLoader(BASE/'templates'),autoescape=select_autoescape(['html']))
ENV.filters['source_time']=lambda t: datetime.fromtimestamp(t,ZoneInfo('UTC')).strftime('%Y-%m-%d %H:%M:%S UTC')
STOP=threading.Event(); WAKE=threading.Event(); LOG=logging.getLogger('media')
DEFAULTS={'source_mode':'json','feed_url':'','allowed_hosts':'','enabled':'0','schedule_mode':'home','hour':'04:00','timezone':'Asia/Shanghai','pages':'3','count':'10','media_path':'/media','auto_upload':'0','bot_token':'','channel':'','bot_admins':'','bot_commands':'0','bot_api':'https://api.telegram.org','max_mb':'2048','min_free_mb':'1024','authorized':'0','bot_mode':'external','local_api_id':'','local_api_hash':'','send_mode':'document','feed_cookie':'','feed_cookie_origin':'','cookie_watch':'0','cookie_interval':'60','cookie_notify':'1','download_engine':'auto','download_referer':'','download_ua':'','download_send_cookie':'0','download_follow_redirects':'1','html_link_pattern':''}

LOCAL_API='http://telegram-bot-api:8081'
LOCAL_CONFIG=Path(os.environ.get('LOCAL_BOT_CONFIG_DIR','/local-bot-config'))
TG_LOCK=threading.RLock()
SOURCE_LOCK=threading.RLock()
COOKIE_CIPHER=Fernet(base64.urlsafe_b64encode(hmac.new(SECRET.encode(),b'remi-source-cookie-v1',hashlib.sha256).digest()))
# Never log request URLs containing bot tokens.
logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)

@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
    try:
        yield c; c.commit()
    except Exception:
        c.rollback(); raise
    finally: c.close()

def password_hash(p,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+':'+hashlib.scrypt(p.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def verify(p,h):
    return hmac.compare_digest(password_hash(p,h.split(':')[0]),h)
def init():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY,hash TEXT NOT NULL,role TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,name TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY,source_key TEXT UNIQUE,title TEXT NOT NULL,url TEXT NOT NULL,path TEXT,sha256 TEXT,download_state TEXT DEFAULT 'pending',upload_state TEXT DEFAULT 'pending',message_id TEXT,error TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY,mode TEXT,n INTEGER,state TEXT DEFAULT 'queued',note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,message TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);''')
        for k,v in DEFAULTS.items(): c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',(k,v))
        for name,role,var in [('admin','admin','ADMIN_PASSWORD'),('viewer','viewer','VIEWER_PASSWORD')]:
            if not c.execute('SELECT 1 FROM users WHERE name=?',(name,)).fetchone():
                p=os.environ.get(var,'')
                if len(p)<12: raise RuntimeError(f'Set {var} with at least 12 characters')
                c.execute('INSERT INTO users VALUES(?,?,?)',(name,password_hash(p),role))
        c.execute("UPDATE jobs SET state='failed',note='服务重启，任务中断' WHERE state='running'")
        c.execute("UPDATE media SET download_state='failed',error='服务重启，下载中断' WHERE download_state='downloading'")
        c.execute("UPDATE media SET upload_state='unknown',error='上传时服务中断，请核对频道后手动重试' WHERE upload_state='uploading'")

def settings():
    with db() as c: return dict(c.execute('SELECT k,v FROM settings').fetchall())
def local_config(s):
    if s['bot_mode']!='local':
        (LOCAL_CONFIG/'credentials').unlink(missing_ok=True)
        return
    if not re.fullmatch(r'[1-9][0-9]{0,11}',s['local_api_id']) or not re.fullmatch(r'[a-fA-F0-9]{32}',s['local_api_hash']):
        raise ValueError('请输入有效 App API ID 和 32 位十六进制 API Hash')
    LOCAL_CONFIG.mkdir(parents=True,exist_ok=True,mode=0o700)
    p=LOCAL_CONFIG/'credentials'; content=s['local_api_id']+'\n'+s['local_api_hash']+'\n'
    if p.exists() and p.read_text()==content: return
    tmp=LOCAL_CONFIG/('credentials.'+secrets.token_hex(8))
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'w') as f: f.write(content)
        tmp.replace(p)
    finally: tmp.unlink(missing_ok=True)

def endpoint(s):
    return LOCAL_API if s['bot_mode']=='local' else s['bot_api'].rstrip('/')

def bot_key(s):
    return hashlib.sha256(s['bot_token'].encode()).hexdigest()

def ready_key(s):
    return hashlib.sha256((s['bot_token']+'\n'+s['local_api_id']+'\n'+s['local_api_hash']).encode()).hexdigest()

def local_ready(s):
    return s.get('local_ready_key')==ready_key(s)

def put_setting(k,v):
    with db() as c: c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))

def event(msg):
    with db() as c:
        c.execute('INSERT INTO events(message) VALUES(?)',(msg[:500],)); c.execute('DELETE FROM events WHERE id < (SELECT COALESCE(MAX(id),0)-1000 FROM events)')
def queue(mode,n):
    if mode not in ('home','pages','trending','random','retry','sync'): raise ValueError('任务类型无效')
    with db() as c:
        if c.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]>=20: raise ValueError('任务队列已满')
        c.execute('INSERT INTO jobs(mode,n) VALUES(?,?)',(mode,max(1,min(int(n),100))))
    WAKE.set()

def checked_url(url,s):
    u=urlsplit(url); hosts={x.strip().lower() for x in s['allowed_hosts'].split(',') if x.strip()}
    if u.scheme!='https' or u.hostname not in hosts or u.username or u.password or u.port not in (None,443): raise ValueError('媒体源必须是已授权 HTTPS 白名单域名')
    return url

def source_origin(url):
    first=next((x.strip() for x in str(url or '').splitlines() if x.strip()),'')
    u=urlsplit(first)
    return f'{u.scheme}://{u.hostname}' if u.scheme in ('https','http') and u.hostname and u.port in (None,80,443) else ''

def source_headers(s,url):
    if not s.get('feed_cookie') or source_origin(url)!=s.get('feed_cookie_origin'):
        return {}
    try: value=COOKIE_CIPHER.decrypt(s['feed_cookie'].encode()).decode('ascii')
    except (InvalidToken,UnicodeError): raise ValueError('Cookie 无法解密，请重新保存')
    return {'Cookie':value}

def source_key(s):
    return hashlib.sha256(json.dumps([s.get(k,'') for k in ('source_mode','feed_url','allowed_hosts','feed_cookie','feed_cookie_origin','authorized')],ensure_ascii=True).encode()).hexdigest()

def source_state(s):
    try: state=json.loads(s.get('source_state','{}'))
    except (ValueError,TypeError): state={}
    return state if state.get('key')==source_key(s) else {}

class SourceAuthError(ValueError): pass

def record_source(s,status,detail):
    with SOURCE_LOCK:
        current=settings()
        if source_key(s)!=source_key(current): return
        state=source_state(current)
        # Transient failures must not clear an existing authentication incident.
        if status=='ok': state={'key':source_key(s),'sent':{},'attempted':{},'incident':False}
        elif status=='auth' and not state.get('incident'):
            state={'key':source_key(s),'sent':{},'attempted':{},'incident':True}
        state.update(key=source_key(s),status=status,detail=detail,checked=time.time())
        put_setting('source_state',json.dumps(state))

def parse_feed_response(r,s):
    if r.status_code in (401,403):
        raise SourceAuthError(f'媒体接口 HTTP {r.status_code}：Cookie 可能失效或权限不足')
    if 300<=r.status_code<400:
        location=r.headers.get('location','').lower()
        if any(x in location for x in ('login','signin','sign-in','auth','sso')):
            raise SourceAuthError('媒体接口跳转到登录/认证页面，Cookie 可能失效')
        raise ValueError('媒体接口重定向，未跟随；请填写正式 JSON 接口地址')
    r.raise_for_status()
    try: data=r.json(); batch=data.get('items') if isinstance(data,dict) else data
    except ValueError:
        if 'text/html' in r.headers.get('content-type','').lower() and s.get('feed_cookie'):
            raise SourceAuthError('媒体接口返回网页而非 JSON，疑似登录失效或接口地址错误')
        raise ValueError('媒体接口未返回有效 JSON')
    if not isinstance(batch,list): raise ValueError('媒体清单格式错误：需要 items 数组')
    for item in batch[:500]:
        if not isinstance(item,dict) or not all(k in item for k in ('id','title','url')):
            raise ValueError('媒体清单格式错误：需要 id、title、url')
        checked_url(str(item['url']),s)
    return batch

class AdvertisedFeedParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links=[]
    def handle_starttag(self,tag,attrs):
        if tag!='link': return
        a=dict(attrs)
        if 'alternate' in (a.get('rel') or '').lower().split() and (a.get('type') or '').split(';')[0].strip().lower()=='application/json' and a.get('href'):
            self.links.append(a['href'])

def resolve_feed_url(client,s):
    if s['authorized']!='1' or not s['feed_url']:
        raise ValueError('请先配置拥有下载和再分发授权的媒体来源')
    url=checked_url(s['feed_url'],s)
    if s.get('source_mode','json')!='auto': return url
    try:
        with client.stream('GET',url,headers=source_headers(s,url)) as r:
            if r.status_code in (401,403):
                raise SourceAuthError(f'媒体来源 HTTP {r.status_code}：Cookie 可能失效或权限不足')
            if 300<=r.status_code<400:
                if any(x in r.headers.get('location','').lower() for x in ('login','signin','sign-in','auth','sso')):
                    raise SourceAuthError('媒体来源跳转到登录/认证页面，Cookie 可能失效')
                raise ValueError('媒体来源发生重定向，请直接填写最终授权地址')
            r.raise_for_status()
            content_type=r.headers.get('content-type','').split(';')[0].strip().lower()
            if content_type=='application/json' or content_type.endswith('+json'): return url
            if content_type not in ('text/html','application/xhtml+xml'):
                raise ValueError('媒体来源未返回网页或 JSON')
            body=bytearray()
            for chunk in r.iter_bytes():
                body.extend(chunk)
                if len(body)>1048576: raise ValueError('媒体来源页面超过 1 MB，停止接口发现')
            parser=AdvertisedFeedParser(); parser.feed(body.decode(r.encoding or 'utf-8',errors='replace'))
        matches=[]
        for href in parser.links:
            candidate=urljoin(url,href)
            try: checked_url(candidate,s)
            except ValueError: continue
            if source_origin(candidate)==source_origin(url) and not urlsplit(candidate).fragment and candidate not in matches:
                matches.append(candidate)
        if len(matches)!=1:
            raise ValueError('未发现唯一的同域授权 JSON 接口；请填写正式接口地址。此功能不解析普通视频网页。')
        return matches[0]
    except SourceAuthError as e:
        record_source(s,'auth',str(e)); raise
    except Exception as e:
        record_source(s,'error',safe_error(e)); raise

def fetch_feed_page(client,s,page,sort,url=None):
    if s['authorized']!='1' or not s['feed_url']: raise ValueError('请先配置拥有下载和再分发授权的媒体来源')
    url=checked_url(url,s) if url else resolve_feed_url(client,s)
    try:
        r=client.get(url,params={'page':page,'sort':sort},headers=source_headers(s,url))
        batch=parse_feed_response(r,s)
    except SourceAuthError as e:
        record_source(s,'auth',str(e)); raise
    except Exception as e:
        record_source(s,'error',safe_error(e)); raise
    record_source(s,'ok','授权 JSON 接口连接成功')
    return batch

def check_source(s):
    if s.get('source_mode') in ('ytdlp','html'):
        try:
            msg=check_ytdlp_source(s,cookie_provider=source_headers) if s['source_mode']=='ytdlp' else check_html_source(s,cookie_provider=source_headers)
        except CollectorAuthError as e:
            record_source(s,'auth',str(e)); raise SourceAuthError(str(e))
        except Exception as e:
            record_source(s,'error',safe_error(e)); raise
        record_source(s,'ok',msg)
        return msg
    with httpx.Client(timeout=20,follow_redirects=False,trust_env=False) as client:
        batch=fetch_feed_page(client,s,1,'latest')
    return f'媒体接口测试成功：第 1 页返回 {len(batch)} 条记录（未下载）'

def cookie_notifications():
    # Retry unsuccessful recipients at most every 30 minutes; once delivered,
    # do not notify that recipient again until a successful source check.
    s=settings(); state=source_state(s)
    if s['authorized']!='1' or s['cookie_notify']!='1' or not s['feed_cookie'] or not state.get('incident'): return
    admins={x.strip() for x in s['bot_admins'].split(',') if re.fullmatch(r'[0-9]+',x.strip())}
    for recipient in admins:
        with SOURCE_LOCK:
            current=settings(); state=source_state(current)
            if source_key(current)!=source_key(s) or not state.get('incident') or current['cookie_notify']!='1' or recipient not in {x.strip() for x in current['bot_admins'].split(',')}: return
            if state.get('sent',{}).get(recipient) or time.time()-state.get('attempted',{}).get(recipient,0)<1800: continue
            state.setdefault('attempted',{})[recipient]=time.time()
            put_setting('source_state',json.dumps(state))
        try:
            tg(current,'sendMessage',data={'chat_id':recipient,'text':'媒体来源认证异常：Cookie 可能已失效，或接口权限不足。请登录管理后台更新 Cookie 并测试媒体来源。'})
        except Exception as e:
            event('Cookie 提醒发送失败：'+safe_error(e)); continue
        with SOURCE_LOCK:
            latest=settings(); state=source_state(latest)
            if source_key(latest)==source_key(s) and state.get('incident'):
                state.setdefault('sent',{})[recipient]=True
                put_setting('source_state',json.dumps(state))
        event('已发送 Cookie 认证异常提醒至管理员私聊')

def cookie_worker():
    while not STOP.is_set():
        try:
            s=settings(); state=source_state(s)
            if s['authorized']=='1' and s['cookie_watch']=='1' and s['feed_cookie'] and s['feed_url'] and time.time()-state.get('checked',0)>=int(s['cookie_interval'])*60:
                try: check_source(s)
                except Exception: pass
            cookie_notifications()
        except Exception as e: LOG.warning('Source monitor: %s',safe_error(e))
        STOP.wait(15)

def feed(s,mode,n):
    if s['authorized']!='1' or not s['feed_url']: raise ValueError('请先配置拥有下载和再分发授权的媒体清单')
    if s.get('source_mode') in ('ytdlp','html'):
        try:
            items=fetch_ytdlp_items(s,mode,n,cookie_provider=source_headers) if s['source_mode']=='ytdlp' else fetch_html_items(s,mode,n,cookie_provider=source_headers)
        except CollectorAuthError as e:
            record_source(s,'auth',str(e)); raise SourceAuthError(str(e))
        except Exception as e:
            record_source(s,'error',safe_error(e)); raise
        record_source(s,'ok',f"{'yt-dlp' if s['source_mode']=='ytdlp' else '网页'}采集成功，返回 {len(items)} 条")
        unique={}
        for i in items:
            key=str(i['id']).strip(); title=str(i['title']).strip(); u=str(i['url']).strip()
            root_u=str(i.get('source_root') or s['feed_url']).strip()
            if not key or not title or not u or len(key)>500: continue
            source=hashlib.sha256((root_u+'\n'+key).encode()).hexdigest()
            unique[source]=(source,title[:500],u)
        with db() as c: existing={r[0] for r in c.execute('SELECT source_key FROM media')}
        if mode in ('random','trending'):
            fresh=[v for k,v in unique.items() if k not in existing]
            return random.sample(fresh,min(n,len(fresh))) if mode=='random' else fresh[:n]
        return list(unique.values())
    items=[]
    pages=1 if mode in ('home','trending') else min(n,100) if mode=='pages' else int(s['pages'])
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as client:
        url=resolve_feed_url(client,s)
        for page in range(1,pages+1):
            batch=fetch_feed_page(client,s,page,'trending' if mode=='trending' else 'latest',url)
            items.extend(batch[:500]);
            if not batch: break
    unique={}
    for i in items:
        key=str(i['id']).strip(); title=str(i['title']).strip(); u=checked_url(str(i['url']),s)
        if not key or not title or len(key)>500: continue
        source=hashlib.sha256((url+'\n'+key).encode()).hexdigest()
        unique[source]=(source,title[:500],u)
    with db() as c: existing={r[0] for r in c.execute('SELECT source_key FROM media')}
    if mode in ('random','trending'):
        fresh=[v for k,v in unique.items() if k not in existing]
        return random.sample(fresh,min(n,len(fresh))) if mode=='random' else fresh[:n]
    return list(unique.values())

def storage_path(value):
    raw=Path(value)
    if not raw.is_absolute() or '..' in raw.parts: raise ValueError('请选择已挂载的媒体目录')
    base=next((Path(root) for root in STORAGE_ROOTS if raw.is_relative_to(Path(root))),None)
    if base is None or not base.is_dir() or base.is_symlink() or base.resolve()!=base:
        raise ValueError('媒体磁盘未挂载或目录无效')
    cur=base
    for part in raw.relative_to(base).parts:
        cur=cur/part
        if cur.is_symlink(): raise ValueError('不允许使用符号链接目录')
    p=raw.resolve()
    if not p.is_relative_to(base): raise ValueError('目录超出媒体根目录')
    return p

def media_dir(s):
    p=storage_path(s['media_path']); p.mkdir(parents=True,exist_ok=True); return p

def archive_dir(s,now=None):
    now=now or datetime.now(ZoneInfo(s['timezone']))
    root=media_dir(s)
    p=storage_path(str(root/now.strftime('%Y')/now.strftime('%m')/now.strftime('%d')))
    p.mkdir(parents=True,exist_ok=True)
    return p

def host_display(p):
    base=next(Path(root) for root in STORAGE_ROOTS if p.is_relative_to(Path(root)))
    return str(Path(STORAGE_ROOTS[str(base)])/p.relative_to(base))


def download(row,s):
    if row['download_state']=='done': return
    if s['authorized']!='1': raise ValueError('未确认媒体授权')
    p=archive_dir(s)
    final=p/(row['source_key']+'.mp4')
    with db() as c: c.execute("UPDATE media SET download_state='downloading',error='' WHERE id=?",(row['id'],))
    temp_file=None
    try:
        temp_file,digest,resolved_title=download_media(row,s,p,cookie_provider=source_headers,stop_event=STOP)
        with db() as c: duplicate=c.execute("SELECT path FROM media WHERE sha256=? AND download_state='done' LIMIT 1",(digest,)).fetchone()
        if duplicate and Path(duplicate['path']).is_file(): temp_file.unlink(missing_ok=True); final=Path(duplicate['path'])
        else: duplicate=None; temp_file.replace(final)
        new_title=resolved_title if (resolved_title and row['title'].startswith(('http://','https://'))) else row['title']
        with db() as c:
            c.execute("UPDATE media SET title=?,path=?,sha256=?,download_state='done',upload_state=?,error='' WHERE id=?",(new_title[:500],str(final),digest,'duplicate' if duplicate else 'pending',row['id']))
    except Exception as e:
        if temp_file: temp_file.unlink(missing_ok=True)
        with db() as c: c.execute("UPDATE media SET download_state='failed',error=? WHERE id=?",(safe_error(e),row['id']))

def safe_error(e):
    if isinstance(e,httpx.HTTPStatusError): return f'HTTP {e.response.status_code}'
    if isinstance(e,httpx.RequestError): return '网络连接失败或超时'
    return str(e)[:250] if isinstance(e,ValueError) else type(e).__name__

def tg_request(endpoint_url,token,method,**kw):
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token): raise ValueError('Bot Token 格式无效')
    with httpx.Client(timeout=httpx.Timeout(600,connect=15),trust_env=False,follow_redirects=False) as client:
        r=client.post(f'{endpoint_url}/bot{token}/{method}',**kw)
        if r.status_code==429: raise ValueError('Telegram 限流，请稍后手动同步')
        if r.status_code in (400,401,403,409): raise ValueError(f'Telegram HTTP {r.status_code}，请检查 Token、权限、会话或频道配置')
        r.raise_for_status(); j=r.json()
        if not j.get('ok'): raise ValueError('Telegram 返回失败')
        return j['result']

def tg(s,method,**kw):
    with TG_LOCK:
        current=settings()
        if (endpoint(current),current['bot_token'])!=(endpoint(s),s['bot_token']): raise ValueError('Telegram 设置已变更，请重试')
        if current['bot_mode']=='local' and not local_ready(current): raise ValueError('请先保存本地 API 配置，再点击切换并测试连接')
        if not s['bot_token']: raise ValueError('请配置机器人 Token')
        return tg_request(endpoint(s),s['bot_token'],method,**kw)

def test_bot(migrate=False):
    if not TG_LOCK.acquire(blocking=False): raise ValueError('Telegram 正在执行任务，请稍后重试')
    try:
        s=settings(); token=s['bot_token']
        if s['bot_mode']=='local': put_setting('local_ready_key','')
        if not token: raise ValueError('请先保存 Bot Token')
        if s['bot_mode']=='local':
            local_config(s)
            # Verify the local TCP listener is available before migrating the bot.
            try:
                with socket.create_connection(('telegram-bot-api',8081),timeout=5): pass
            except OSError: raise ValueError('本地 API 正在启动或无法连接，请稍后重试')
            if s.get('local_migrated_bot')!=bot_key(s):
                if not migrate: raise ValueError('首次切换需要点击切换并测试连接')
                if tg_request('https://api.telegram.org',token,'logOut') is not True: raise ValueError('官方 API 注销失败')
                put_setting('local_migrated_bot',bot_key(s))
            result=tg_request(LOCAL_API,token,'getMe')
        else:
            result=tg_request(endpoint(s),token,'getMe')
        if s['channel']:
            # Check membership and channel access, without sending a message.
            chat=tg_request(endpoint(s),token,'getChat',data={'chat_id':s['channel']})
            if chat.get('type')=='channel':
                member=tg_request(endpoint(s),token,'getChatMember',data={'chat_id':s['channel'],'user_id':str(result['id'])})
                if member.get('status')!='creator' and not (member.get('status')=='administrator' and member.get('can_post_messages')): raise ValueError('机器人没有频道发布权限')
        if s['bot_mode']=='local': put_setting('local_ready_key',ready_key(s))
        return '连接成功：@'+str(result.get('username','bot'))+'；'+('已检查频道访问权限' if s['channel'] else '尚未填写频道')
    finally: TG_LOCK.release()

def upload(row,s):
    if row['download_state']!='done' or row['upload_state'] in ('done','duplicate','unknown'): return
    if s['authorized']!='1': return
    if not s['bot_token'] or not s['channel']: return
    try:
        p=storage_path(row['path']); limit=50 if endpoint(s)=='https://api.telegram.org' else 2000
        if p.stat().st_size>limit*1000**2: raise ValueError(f'超过 Telegram {limit} MB 上传上限')
        with db() as c: c.execute("UPDATE media SET upload_state='uploading' WHERE id=?",(row['id'],))
        with p.open('rb') as f:
            data={'chat_id':s['channel'],'caption':row['title'][:1024]}
            if s['send_mode']=='document': result=tg(s,'sendDocument',data=data,files={'document':(p.name,f,'video/mp4')})
            else: result=tg(s,'sendVideo',data={**data,'supports_streaming':'true'},files={'video':(p.name,f,'video/mp4')})
        with db() as c: c.execute("UPDATE media SET upload_state='done',message_id=?,error='' WHERE id=?",(str(result['message_id']),row['id']))
        time.sleep(1.1)
    except Exception as e:
        state='unknown' if isinstance(e,httpx.RequestError) or (isinstance(e,httpx.HTTPStatusError) and e.response.status_code>=500) else 'failed'
        with db() as c: c.execute('UPDATE media SET upload_state=?,error=? WHERE id=?',(state,safe_error(e),row['id']))

def process(job):
    s=settings(); mode=job['mode']; n=job['n']
    if mode not in ('retry','sync'):
        items=feed(s,mode,n)
        with db() as c:
            for k,t,u in items: c.execute('INSERT OR IGNORE INTO media(source_key,title,url) VALUES(?,?,?)',(k,t,u))
            rows=[c.execute('SELECT * FROM media WHERE source_key=?',(k,)).fetchone() for k,_,_ in items]
    else:
        with db() as c: rows=c.execute("SELECT * FROM media WHERE "+("download_state IN ('pending','failed')" if mode=='retry' else "download_state='done' AND upload_state IN ('pending','failed')")+' ORDER BY id LIMIT ?',(n,)).fetchall()
    for row in rows:
        if STOP.is_set(): break
        if mode!='sync': download(row,s)
        if s['auto_upload']=='1' or mode=='sync':
            with db() as c: current=c.execute('SELECT * FROM media WHERE id=?',(row['id'],)).fetchone()
            upload(current,s)
    return f'检查/处理 {len(rows)} 条记录；详细结果见媒体列表'

def worker():
    while not STOP.is_set():
        try:
            s=settings(); now=datetime.now(ZoneInfo(s['timezone'])); stamp=now.date().isoformat()
            if s['enabled']=='1' and now.strftime('%H:%M')>=s['hour'] and s.get('last_schedule')!=stamp:
                queue(s['schedule_mode'],int(s['pages'] if s['schedule_mode']=='pages' else s['count']))
                with db() as c: c.execute("INSERT OR REPLACE INTO settings VALUES('last_schedule',?)",(stamp,))
            with db() as c:
                job=c.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
                if job: c.execute("UPDATE jobs SET state='running' WHERE id=?",(job['id'],))
            if job:
                try: note=process(job); state='done'
                except Exception as e: note=safe_error(e); state='failed'
                with db() as c: c.execute('UPDATE jobs SET state=?,note=? WHERE id=?',(state,note,job['id']))
                continue
        except Exception as e: LOG.error('Worker error: %s',safe_error(e))
        WAKE.wait(10); WAKE.clear()

def bot_worker():
    offset=0
    while not STOP.is_set():
        try:
            s=settings(); admins={x.strip() for x in s['bot_admins'].split(',') if x.strip()}
            if s['bot_commands']!='1' or not admins or not s['bot_token']: STOP.wait(10); continue
            updates=tg(s,'getUpdates',data={'offset':str(offset),'timeout':'15','allowed_updates':'["message"]'})
            for u in updates:
                offset=max(offset,u['update_id']+1); m=u.get('message',{}); sender=str(m.get('from',{}).get('id','')); chat=m.get('chat',{})
                if sender not in admins or chat.get('type')!='private': continue
                cmd=m.get('text','').split(' ')[0].split('@')[0]
                if cmd=='/run': queue('home',1); reply='首页任务已进入队列'
                elif cmd=='/status':
                    with db() as c: reply='已下载：'+str(c.execute("SELECT count(*) FROM media WHERE download_state='done'").fetchone()[0])+'；已上传：'+str(c.execute("SELECT count(*) FROM media WHERE upload_state='done'").fetchone()[0])
                else: reply='/status 查询状态；/run 执行首页任务'
                tg(s,'sendMessage',data={'chat_id':str(chat['id']),'text':reply})
        except Exception as e: LOG.warning('Bot polling: %s',safe_error(e)); STOP.wait(15)

@asynccontextmanager
async def life(app):
    init(); local_config(settings()); STOP.clear(); threading.Thread(target=worker,daemon=True).start(); threading.Thread(target=bot_worker,daemon=True).start(); threading.Thread(target=cookie_worker,daemon=True).start(); yield; STOP.set(); WAKE.set()
app=FastAPI(lifespan=life,docs_url=None,redoc_url=None,openapi_url=None)
app.mount('/static',StaticFiles(directory=BASE/'static'),name='static')

def sign(s): return hmac.new(SECRET.encode(),s.encode(),hashlib.sha256).hexdigest()
def user(req):
    token=req.cookies.get('sid','')
    if not token or len(token)>128: return None
    with db() as c: return c.execute('SELECT users.name,role FROM sessions JOIN users USING(name) WHERE token=? AND expires>?',(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
def require(req,admin=False):
    u=user(req)
    if not u: raise HTTPException(401,'请先登录')
    if admin and u['role']!='admin': raise HTTPException(403,'需要管理员权限')
    return u

def render(req,template,**ctx):
    u=user(req); nonce=req.cookies.get('sid',''); return HTMLResponse(ENV.get_template(template).render(user=u,csrf=sign(nonce),**ctx))
def redirect(url): return RedirectResponse(url,status_code=303)
async def form(req,csrf=True):
    body=await req.body()
    if len(body)>32768: raise HTTPException(413)
    f={k:v[-1] for k,v in parse_qs(body.decode(),keep_blank_values=True).items()}
    if csrf and not hmac.compare_digest(f.get('csrf',''),sign(req.cookies.get('sid',''))): raise HTTPException(403,'CSRF')
    return f
@app.middleware('http')
async def headers(req,call_next):
    response=await call_next(req); response.headers['X-Content-Type-Options']='nosniff'; response.headers['X-Frame-Options']='DENY'; response.headers['Referrer-Policy']='no-referrer'; response.headers['Cache-Control']='no-store'; return response
@app.get('/')
def home(req:Request): return redirect('/library' if user(req) else '/login')
@app.get('/login')
def login_page(req:Request):
    r=render(req,'login.html',error=''); nonce=secrets.token_urlsafe(32); r.set_cookie('login_nonce',nonce,httponly=True,samesite='strict',secure=os.environ.get('COOKIE_SECURE')=='1',max_age=600); r.body=ENV.get_template('login.html').render(user=None,error='',csrf=sign(nonce)).encode(); r.headers['content-length']=str(len(r.body)); return r
FAIL={}; LOCK=threading.Lock()
@app.post('/login')
async def login(req:Request):
    f=await form(req,False); nonce=req.cookies.get('login_nonce','')
    if not nonce or not hmac.compare_digest(f.get('csrf',''),sign(nonce)): raise HTTPException(403,'CSRF')
    name=f.get('name','')[:100]; key=req.client.host if req.client else 'unknown'; now=time.time()
    with LOCK:
        FAIL[key]=[t for t in FAIL.get(key,[]) if now-t<300]
        if len(FAIL[key])>=10: raise HTTPException(429,'登录次数过多')
        FAIL[key].append(now)
    with db() as c: u=c.execute('SELECT * FROM users WHERE name=?',(name,)).fetchone()
    if not u or not verify(f.get('password','')[:256],u['hash']): return HTMLResponse(ENV.get_template('login.html').render(user=None,error='账号或密码错误',csrf=sign(nonce)),401)
    token=secrets.token_urlsafe(32)
    with db() as c:
        c.execute('DELETE FROM sessions WHERE expires<?',(now,)); c.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),name,now+86400*7))
    r=redirect('/admin' if u['role']=='admin' else '/library'); r.set_cookie('sid',token,httponly=True,samesite='strict',secure=os.environ.get('COOKIE_SECURE')=='1',max_age=86400*7); r.delete_cookie('login_nonce'); return r
@app.post('/logout')
async def logout(req:Request):
    await form(req); token=req.cookies.get('sid','')
    with db() as c: c.execute('DELETE FROM sessions WHERE token=?',(hashlib.sha256(token.encode()).hexdigest(),))
    r=redirect('/login'); r.delete_cookie('sid'); return r
@app.get('/library')
def library(req:Request,q:str='',page:int=1):
    if not user(req): return redirect('/login')
    page=max(1,page)
    with db() as c:
        rows=c.execute("SELECT * FROM media WHERE download_state='done' AND title LIKE ? ORDER BY id DESC LIMIT 24 OFFSET ?",('%'+q+'%',(page-1)*24)).fetchall()
    return render(req,'library.html',rows=rows,q=q,page=page)
@app.get('/watch/{mid}')
def watch(req:Request,mid:int):
    if not user(req): return redirect('/login')
    with db() as c: row=c.execute("SELECT * FROM media WHERE id=? AND download_state='done'",(mid,)).fetchone()
    if not row: raise HTTPException(404)
    return render(req,'watch.html',row=row)
@app.get('/video/{mid}')
def video(req:Request,mid:int):
    require(req)
    with db() as c: row=c.execute("SELECT path FROM media WHERE id=? AND download_state='done'",(mid,)).fetchone()
    if not row or not row['path']: raise HTTPException(404)
    try: p=storage_path(row['path'])
    except (ValueError,OSError): raise HTTPException(403)
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p,media_type='video/mp4')
@app.get('/admin')
def admin(req:Request):
    if not user(req): return redirect('/login')
    require(req,True); s=settings()
    with db() as c:
        rows=c.execute('SELECT * FROM media ORDER BY id DESC LIMIT 100').fetchall(); jobs=c.execute('SELECT * FROM jobs ORDER BY id DESC LIMIT 30').fetchall(); counts=[c.execute('SELECT count(*) FROM media '+where).fetchone()[0] for where in ['',"WHERE download_state='done'","WHERE upload_state='done'","WHERE download_state='failed' OR upload_state IN ('failed','unknown')"]]
    return render(req,'admin.html',s=s,source=source_state(s),local_is_ready=local_ready(s),rows=rows,jobs=jobs,counts=counts,msg=req.query_params.get('msg',''))
@app.get('/api/storage/directories')
def storage_directories(req:Request,path:str='/storage'):
    require(req,True)
    try:
        if path=='/storage':
            disks=[]
            for root,host in STORAGE_ROOTS.items():
                try:
                    p=storage_path(root); usage=shutil.disk_usage(p)
                    disks.append({'name':host,'path':root,'free_bytes':usage.free,'total_bytes':usage.total})
                except (OSError,ValueError): continue
            return {'path':'/storage','host_path':'已挂载的媒体磁盘','parent':None,'directories':disks,'truncated':False,'free_bytes':0,'total_bytes':0,'virtual':True}
        p=storage_path(path)
        if not p.is_dir(): raise ValueError('目录不存在')
        children=[]
        for child in p.iterdir():
            if child.is_symlink() or not child.is_dir(): continue
            children.append({'name':child.name,'path':str(child)})
        children.sort(key=lambda x:x['name'].casefold())
        usage=shutil.disk_usage(p)
        return {'path':str(p),'host_path':host_display(p),'parent':'/storage' if str(p) in STORAGE_ROOTS else str(p.parent),'directories':children[:1000],'truncated':len(children)>1000,'free_bytes':usage.free,'total_bytes':usage.total}
    except (OSError,ValueError) as e:
        raise HTTPException(400,safe_error(e))

@app.post('/settings')
async def save(req:Request):
    require(req,True); f=await form(req)
    return await run_in_threadpool(save_settings,req,f)

def save_settings(req,f):
    s=settings()
    try:
        for k in DEFAULTS:
            if k in ('enabled','auto_upload','bot_commands','authorized','cookie_watch','cookie_notify','download_send_cookie','download_follow_redirects'): s[k]='1' if k in f else '0'
            elif k in ('feed_cookie','feed_cookie_origin'): continue
            elif k in ('bot_token','local_api_hash'):
                if f.get(k): s[k]=f[k].strip()
            elif k in f: s[k]=f[k].strip()
        if s['schedule_mode'] not in ('home','pages','trending','random'): raise ValueError('定时类型无效')
        datetime.strptime(s['hour'],'%H:%M'); ZoneInfo(s['timezone']); media_dir(s)
        for k,lo,hi in [('pages',1,100),('count',1,100),('max_mb',1,10000),('min_free_mb',0,1000000)]:
            if not lo<=int(s[k])<=hi: raise ValueError(k+' 超出范围')
        if s['source_mode'] not in ('json','auto','ytdlp','html'): raise ValueError('媒体来源模式无效')
        if s['download_engine'] not in ('auto','direct','hls','ytdlp'): raise ValueError('下载引擎模式无效')
        if s['download_referer']:
            ref=urlsplit(s['download_referer'])
            if ref.scheme not in ('http','https') or not ref.hostname or any(ord(ch)<32 or ord(ch)>=127 for ch in s['download_referer']): raise ValueError('自定义 Referer 格式无效')
        if s['download_ua'] and (len(s['download_ua'])>512 or any(ord(ch)<32 or ord(ch)>=127 for ch in s['download_ua'])):
            raise ValueError('自定义 User-Agent 必须为单行 ASCII 字符且不超过 512 字符')
        if s['feed_url']:
            if s['source_mode'] in ('ytdlp','html'):
                lines=[x.strip() for x in s['feed_url'].splitlines() if x.strip()]
                if len(lines)>10: raise ValueError('媒体来源地址最多 10 行')
                for line in lines: validate_media_url(line.replace('{page}','1'),s,allow_empty_whitelist=True)
                s['feed_url']='\n'.join(lines)
            else:
                checked_url(s['feed_url'],s)
        if not 5<=int(s['cookie_interval'])<=1440: raise ValueError('Cookie 检测间隔须为 5–1440 分钟')
        if f.get('clear_cookie')=='1': s['feed_cookie']=s['feed_cookie_origin']=''
        elif f.get('source_cookie'):
            value=f['source_cookie'].strip()
            if not value or len(value)>8192 or not all(32<=ord(ch)<127 for ch in value): raise ValueError('Cookie 格式无效，请填写单行 Cookie 请求头值')
            if not s['feed_url']: raise ValueError('请先填写授权媒体来源地址')
            s['feed_cookie']=COOKIE_CIPHER.encrypt(value.encode('ascii')).decode(); s['feed_cookie_origin']=source_origin(s['feed_url'])
        elif s['feed_cookie'] and source_origin(s['feed_url'])!=s['feed_cookie_origin']:
            raise ValueError('媒体接口域名已变更，请重新填写或清除旧 Cookie')
        if s['bot_mode'] not in ('local','external') or s['send_mode'] not in ('video','document'): raise ValueError('Telegram 模式无效')
        api=urlsplit(s['bot_api']);
        if api.scheme not in ('http','https') or not api.hostname or api.username or api.password or api.query or api.fragment: raise ValueError('Bot API 地址无效')
        if not TG_LOCK.acquire(timeout=40): raise ValueError('Telegram 正在执行任务，请稍后保存')
        try:
            old=settings()
            if old['bot_mode']=='local' and old.get('local_migrated_bot')==bot_key(old) and old['bot_token']==s['bot_token'] and s['bot_mode']!='local':
                raise ValueError('该机器人已迁移至本地 API。返回官方服务前请先使用后台的关闭本地会话功能，再等待 Telegram 限制解除。')
            local_config(s)
            with SOURCE_LOCK, db() as c:
                for k in DEFAULTS: c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,s[k]))
            # Avoid polling or uploading until an explicit connection test succeeds.
            if old['bot_mode']!=s['bot_mode'] or ready_key(old)!=ready_key(s) or old['channel']!=s['channel']: put_setting('local_ready_key','')
        finally: TG_LOCK.release()
        WAKE.set(); return redirect('/admin?msg=设置已保存')
    except Exception as e: return HTMLResponse(ENV.get_template('error.html').render(user=user(req),csrf=sign(req.cookies.get('sid','')),msg=safe_error(e)),400)
@app.post('/hls/selftest')
async def hls_selftest(req:Request):
    require(req,True); await form(req)
    from urllib.parse import quote
    try:
        result=await run_in_threadpool(run_selftest)
        msg=f"M3U8 自检通过：{result['segments']} 个分片，MP4 {result['duration']} 秒，H.264/AAC，解码视频 SHA-256 一致；测试文件已清理。"
    except Exception as e:
        msg='M3U8 自检失败：'+safe_error(e)
    return redirect('/admin?msg='+quote(msg))

@app.post('/source/test')
async def source_test(req:Request):
    require(req,True); await form(req)
    try: msg=await run_in_threadpool(check_source,settings())
    except Exception as e: msg=safe_error(e)
    from urllib.parse import quote
    return redirect('/admin?msg='+quote(msg))

@app.post('/telegram/test')
async def telegram_test(req:Request):
    require(req,True); f=await form(req)
    try: msg=await run_in_threadpool(test_bot,f.get('migrate')=='1')
    except Exception as e: msg=safe_error(e)
    from urllib.parse import quote
    return redirect('/admin?msg='+quote(msg))

def release_local():
    if not TG_LOCK.acquire(blocking=False): raise ValueError('Telegram 正在执行任务，请稍后重试')
    try:
        s=settings()
        if s['bot_mode']!='local' or s.get('local_migrated_bot')!=bot_key(s): raise ValueError('当前机器人未迁移到内置 API')
        tg_request(LOCAL_API,s['bot_token'],'deleteWebhook')
        if tg_request(LOCAL_API,s['bot_token'],'close') is not True: raise ValueError('本地会话关闭失败')
        with db() as c:
            for k,v in {'local_ready_key':'','local_migrated_bot':'','bot_mode':'external','bot_api':'https://api.telegram.org','auto_upload':'0','bot_commands':'0'}.items():
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,v))
        (LOCAL_CONFIG/'credentials').unlink(missing_ok=True)
        return '已关闭本地会话并暂停自动上传、机器人命令。等待 Telegram 限制解除后测试官方 API。'
    finally: TG_LOCK.release()

@app.post('/telegram/release')
async def telegram_release(req:Request):
    require(req,True); f=await form(req)
    if f.get('confirm')!='1': raise HTTPException(400,'请确认关闭本地会话')
    try: msg=await run_in_threadpool(release_local)
    except Exception as e: msg=safe_error(e)
    from urllib.parse import quote
    return redirect('/admin?msg='+quote(msg))

@app.post('/jobs')
async def jobs(req:Request):
    require(req,True); f=await form(req)
    try: queue(f.get('mode',''),int(f.get('n','1')))
    except ValueError as e: raise HTTPException(400,str(e))
    return redirect('/admin?msg=任务已加入队列')
@app.post('/enqueue')
async def enqueue(req:Request):
    require(req,True); f=await form(req); s=settings()
    from urllib.parse import quote
    if s['authorized']!='1': return redirect('/admin?msg='+quote('请先勾选确认已获得下载及再分发授权并保存'))
    raw_lines=[line.strip() for line in f.get('urls','').splitlines() if line.strip()]
    custom_title=f.get('title','').strip()[:500]
    if not raw_lines: return redirect('/admin?msg='+quote('请输入至少一条视频或页面链接'))
    if len(raw_lines)>50: return redirect('/admin?msg='+quote('单次最多提交 50 条链接'))
    added=0
    try:
        validated=[validate_media_url(line,s,allow_empty_whitelist=True) for line in raw_lines]
        with db() as c:
            for u in validated:
                sk=hashlib.sha256(('manual\n'+u).encode()).hexdigest()
                title=custom_title if (custom_title and len(validated)==1) else u[:500]
                cur=c.execute('INSERT OR IGNORE INTO media(source_key,title,url) VALUES(?,?,?)',(sk,title,u))
                if cur.rowcount: added+=1
        queue('retry',max(1,len(validated)))
    except Exception as e:
        return redirect('/admin?msg='+quote('提交失败：'+safe_error(e)))
    return redirect('/admin?msg='+quote(f'已新增 {added} 条媒体并加入下载队列'))
@app.post('/retry/{mid}')
async def retry_item(req:Request,mid:int):
    require(req,True); await form(req)
    with db() as c:
        c.execute("UPDATE media SET download_state='pending',error='' WHERE id=? AND download_state='failed'",(mid,))
    try: queue('retry',1)
    except ValueError: pass
    return redirect('/admin?msg=已加入重试下载队列')
@app.post('/reconcile/{mid}')
async def reconcile(req:Request,mid:int):
    require(req,True); f=await form(req); action=f.get('action')
    if action not in ('done','failed'): raise HTTPException(400)
    with db() as c: c.execute("UPDATE media SET upload_state=?,error='' WHERE id=? AND upload_state='unknown'",(action,mid))
    return redirect('/admin')
@app.get('/account')
def account(req:Request):
    require(req); return render(req,'account.html',msg='')
@app.post('/account')
async def change(req:Request):
    u=require(req); f=await form(req); new=f.get('new','')
    with db() as c:
        row=c.execute('SELECT hash FROM users WHERE name=?',(u['name'],)).fetchone()
        if not 12<=len(new)<=256 or not verify(f.get('old','')[:256],row['hash']): return render(req,'account.html',msg='旧密码错误或新密码少于12位')
        c.execute('UPDATE users SET hash=? WHERE name=?',(password_hash(new),u['name'])); c.execute('DELETE FROM sessions WHERE name=?',(u['name'],))
    r=redirect('/login'); r.delete_cookie('sid'); return r
