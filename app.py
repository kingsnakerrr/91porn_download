import os, sqlite3, secrets, hashlib, hmac, json, time, threading, random, shutil, logging
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager, contextmanager
from urllib.parse import parse_qs, urlsplit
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
STOP=threading.Event(); WAKE=threading.Event(); LOG=logging.getLogger('media')
DEFAULTS={'feed_url':'','allowed_hosts':'','enabled':'0','schedule_mode':'home','hour':'04:00','timezone':'Asia/Shanghai','pages':'3','count':'10','media_path':'/media','auto_upload':'0','bot_token':'','channel':'','bot_admins':'','bot_commands':'0','bot_api':'https://api.telegram.org','max_mb':'2048','min_free_mb':'1024','authorized':'0'}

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

def feed(s,mode,n):
    if s['authorized']!='1' or not s['feed_url']: raise ValueError('请先配置拥有下载和再分发授权的媒体清单')
    url=checked_url(s['feed_url'],s); items=[]
    pages=1 if mode in ('home','trending') else min(n,100) if mode=='pages' else int(s['pages'])
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as client:
        for page in range(1,pages+1):
            r=client.get(url,params={'page':page,'sort':'trending' if mode=='trending' else 'latest'})
            r.raise_for_status(); data=r.json(); batch=data['items'] if isinstance(data,dict) else data
            if not isinstance(batch,list): raise ValueError('媒体清单格式错误')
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
    p=archive_dir(s); lim=int(s['max_mb'])*1024**2; free=int(s['min_free_mb'])*1024**2
    temp=p/(row['source_key']+'.part'); final=p/(row['source_key']+'.mp4')
    with db() as c: c.execute("UPDATE media SET download_state='downloading',error='' WHERE id=?",(row['id'],))
    try:
        h=hashlib.sha256(); total=0
        with httpx.Client(timeout=httpx.Timeout(60,connect=15),follow_redirects=False,trust_env=False) as client:
            with client.stream('GET',checked_url(row['url'],s)) as r:
                r.raise_for_status(); typ=r.headers.get('content-type','').split(';')[0].lower()
                if typ not in ('video/mp4','application/octet-stream'): raise ValueError('仅支持直接 MP4 文件')
                if int(r.headers.get('content-length','0'))>lim: raise ValueError('超出下载大小限制')
                with temp.open('wb') as f:
                    for chunk in r.iter_bytes(1024*1024):
                        total+=len(chunk)
                        if total>lim or shutil.disk_usage(p).free-len(chunk)<free: raise ValueError('文件超限或磁盘剩余不足')
                        h.update(chunk); f.write(chunk)
        if total<12: raise ValueError('文件为空或无效')
        with temp.open('rb') as f:
            if f.read(12)[4:8]!=b'ftyp': raise ValueError('非标准 MP4 文件')
        digest=h.hexdigest()
        with db() as c: duplicate=c.execute("SELECT path FROM media WHERE sha256=? AND download_state='done' LIMIT 1",(digest,)).fetchone()
        if duplicate and Path(duplicate['path']).is_file(): temp.unlink(); final=Path(duplicate['path'])
        else: duplicate=None; temp.replace(final)
        with db() as c:
            c.execute("UPDATE media SET path=?,sha256=?,download_state='done',upload_state=?,error='' WHERE id=?",(str(final),digest,'duplicate' if duplicate else 'pending',row['id']))
    except Exception as e:
        temp.unlink(missing_ok=True)
        with db() as c: c.execute("UPDATE media SET download_state='failed',error=? WHERE id=?",(safe_error(e),row['id']))

def safe_error(e):
    if isinstance(e,httpx.HTTPStatusError): return f'HTTP {e.response.status_code}'
    if isinstance(e,httpx.RequestError): return '网络连接失败或超时'
    return str(e)[:250] if isinstance(e,ValueError) else type(e).__name__

def tg(s,method,**kw):
    token=s['bot_token']; endpoint=s['bot_api'].rstrip('/')
    if not token or not s['channel']: raise ValueError('请配置机器人和频道')
    with httpx.Client(timeout=httpx.Timeout(600,connect=15),trust_env=False) as client:
        r=client.post(f'{endpoint}/bot{token}/{method}',**kw)
        if r.status_code==429: raise ValueError('Telegram 限流，请稍后手动同步')
        r.raise_for_status(); j=r.json()
        if not j.get('ok'): raise ValueError('Telegram 返回失败')
        return j['result']

def upload(row,s):
    if row['download_state']!='done' or row['upload_state'] in ('done','duplicate','unknown'): return
    if s['authorized']!='1': return
    if not s['bot_token'] or not s['channel']: return
    try:
        p=storage_path(row['path']); limit=50 if s['bot_api'].rstrip('/')=='https://api.telegram.org' else 2000
        if p.stat().st_size>limit*1000**2: raise ValueError(f'超过 Telegram {limit} MB 上传上限')
        with db() as c: c.execute("UPDATE media SET upload_state='uploading' WHERE id=?",(row['id'],))
        with p.open('rb') as f: result=tg(s,'sendVideo',data={'chat_id':s['channel'],'caption':row['title'][:1024],'supports_streaming':'true'},files={'video':(p.name,f,'video/mp4')})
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
    init(); STOP.clear(); threading.Thread(target=worker,daemon=True).start(); threading.Thread(target=bot_worker,daemon=True).start(); yield; STOP.set(); WAKE.set()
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
    return render(req,'admin.html',s=s,rows=rows,jobs=jobs,counts=counts,msg=req.query_params.get('msg',''))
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
    require(req,True); f=await form(req); s=settings()
    try:
        for k in DEFAULTS:
            if k in ('enabled','auto_upload','bot_commands','authorized'): s[k]='1' if k in f else '0'
            elif k=='bot_token':
                if f.get(k): s[k]=f[k].strip()
            elif k in f: s[k]=f[k].strip()
        if s['schedule_mode'] not in ('home','pages','trending','random'): raise ValueError('定时类型无效')
        datetime.strptime(s['hour'],'%H:%M'); ZoneInfo(s['timezone']); media_dir(s)
        for k,lo,hi in [('pages',1,100),('count',1,100),('max_mb',1,10000),('min_free_mb',0,1000000)]:
            if not lo<=int(s[k])<=hi: raise ValueError(k+' 超出范围')
        if s['feed_url']: checked_url(s['feed_url'],s)
        api=urlsplit(s['bot_api']);
        if api.scheme not in ('http','https') or not api.hostname or api.username or api.password or api.query or api.fragment: raise ValueError('Bot API 地址无效')
        with db() as c:
            for k in DEFAULTS: c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,s[k]))
        WAKE.set(); return redirect('/admin?msg=设置已保存')
    except Exception as e: return HTMLResponse(ENV.get_template('error.html').render(user=user(req),csrf=sign(req.cookies.get('sid','')),msg=safe_error(e)),400)
@app.post('/jobs')
async def jobs(req:Request):
    require(req,True); f=await form(req)
    try: queue(f.get('mode',''),int(f.get('n','1')))
    except ValueError as e: raise HTTPException(400,str(e))
    return redirect('/admin?msg=任务已加入队列')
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
