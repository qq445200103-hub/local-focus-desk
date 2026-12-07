import os, json, sqlite3, hashlib, secrets, time, threading, uuid, csv, io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'data' / 'boss.sqlite3'
DB.parent.mkdir(exist_ok=True)
HOST = '127.0.0.1'
PORT = int(os.getenv('BOSS_PORT', '8765'))
LOCK = threading.RLock()

def db():
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c

def init():
    with db() as c:
        c.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,day TEXT NOT NULL,title TEXT NOT NULL,category TEXT NOT NULL,description TEXT NOT NULL, start TEXT,deadline TEXT, estimate INTEGER NOT NULL, focused INTEGER NOT NULL DEFAULT 0, running_since REAL,status TEXT NOT NULL DEFAULT 'pending', completed TEXT,evidence TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,task_id TEXT,kind TEXT NOT NULL, at TEXT NOT NULL,detail TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS reports(kind TEXT NOT NULL,period TEXT NOT NULL,created TEXT NOT NULL,content TEXT NOT NULL,PRIMARY KEY(kind,period));
        CREATE TABLE IF NOT EXISTS delivery(id TEXT PRIMARY KEY,kind TEXT,period TEXT,status TEXT,detail TEXT,at TEXT);
        ''')
        c.execute("INSERT OR IGNORE INTO settings VALUES('timezone','Asia/Shanghai')")
        c.execute("INSERT OR IGNORE INTO settings VALUES('ai_enabled','false')")

def setting(c,k,default=''):
    r=c.execute('SELECT v FROM settings WHERE k=?',(k,)).fetchone()
    return r[0] if r else default

def now(c):
    return datetime.now(getzone(setting(c,'timezone','Asia/Shanghai')))

def getzone(name):
    if name=='Asia/Shanghai': return timezone(timedelta(hours=8),name)
    if name in ('UTC','Etc/UTC'): return timezone.utc
    return ZoneInfo(name)

def encodepw(p,s): return hashlib.pbkdf2_hmac('sha256',p.encode(),bytes.fromhex(s),250000).hex()
def stamp(): return datetime.now(timezone.utc).isoformat()
def report(c,kind,period,refresh=False):
    end=datetime.fromisoformat(period).date(); start=end-timedelta(days=6 if kind=='weekly' else 0)
    tasks=c.execute('SELECT * FROM tasks WHERE day BETWEEN ? AND ? ORDER BY day,start',(str(start),str(end))).fetchall()
    events=c.execute("SELECT e.* FROM events e JOIN tasks t ON t.id=e.task_id WHERE t.day BETWEEN ? AND ? AND e.kind IN ('adjust','skip') ORDER BY e.at",(str(start),str(end))).fetchall()
    work=[t for t in tasks if t['category'] in ('产品','客户','自媒体')]
    completed=sum(t['status']=='done' for t in work)
    lines=[('周报' if kind=='weekly' else '日报')+'  '+str(start)+((' 至 '+str(end)) if start!=end else ''), '事实：']
    wakes=c.execute("SELECT at,detail FROM events WHERE kind='wake' ORDER BY at DESC").fetchall()
    wake=[w['detail'] for w in wakes if w['detail'].startswith(str(end)+' ')]
    lines.append('起床时间：'+(wake[0] if wake else '未记录'))
    lines.append('工作任务完成率：'+(f'{completed}/{len(work)}（{completed/len(work)*100:.0f}%）' if work else '未记录'))
    for cat in ('产品','客户','自媒体','运动','家庭','休息'):
        group=[t for t in tasks if t['category']==cat]
        lines.append(cat+'：'+('；'.join(f"{t['day']} {t['title']} [{t['status']}] {t['start'] or '未记录'}—{t['deadline'] or '未记录'} 专注 {t['focused']//60} 分钟" for t in group) if group else '未记录'))
    lines.append('调整与跳过：'+('；'.join(e['detail'] or e['kind'] for e in events) if events else '未记录'))
    if kind=='weekly':
        for n in range(7):
            d=str(start+timedelta(days=n)); seconds=sum(t['focused'] for t in tasks if t['day']==d)
            lines.append(f'{d} 专注：{seconds//60} 分钟' if any(t['day']==d for t in tasks) else f'{d} 专注：未记录')
        lines.append('作息稳定性：未记录（需记录连续起床与睡眠时间）')
    lines += ['问题与建议（规则提示，并非行为事实）：','检查未完成任务是否过多；优先保障家庭、运动和休息。健康及家庭紧急事务的调整不作为惩罚。']
    content='\n'.join(lines)
    c.execute(('INSERT OR REPLACE' if refresh else 'INSERT OR IGNORE')+' INTO reports VALUES(?,?,?,?)',(kind,period,stamp(),content))
    return c.execute('SELECT content FROM reports WHERE kind=? AND period=?',(kind,period)).fetchone()[0]

def scheduler():
    while True:
        try:
            with LOCK, db() as c:
                n=now(c)
                # Catch up the previous seven local calendar days after downtime.
                for offset in range(7,-1,-1):
                    d=(n-timedelta(days=offset)).date(); end=datetime.combine(d,datetime.min.time(),tzinfo=n.tzinfo)
                    if n >= end+timedelta(hours=22,minutes=45): report(c,'daily',str(d))
                    if d.weekday()==6 and n >= end+timedelta(hours=22,minutes=55): report(c,'weekly',str(d))
        except Exception as e: print('scheduler:',type(e).__name__,str(e),flush=True)
        time.sleep(30)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args): pass
    def respond(self,obj,code=200,headers=None):
        b=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0'))
        if n>100000: raise ValueError('请求过大')
        return json.loads(self.rfile.read(n) or b'{}')
    def authorized(self,c):
        cookie=SimpleCookie(); cookie.load(self.headers.get('Cookie','')); token=cookie.get('boss_session')
        return bool(token and c.execute('SELECT 1 FROM sessions WHERE token=? AND expires>?',(token.value,time.time())).fetchone())
    def do_GET(self):
        path=self.path.split('?')[0]
        if not path.startswith('/api/'):
            name={'/':'index.html','/manifest.webmanifest':'manifest.webmanifest','/sw.js':'sw.js','/app.js':'app.js','/style.css':'style.css','/icon.svg':'icon.svg'}.get(path)
            if not name: self.send_error(404); return
            b=(ROOT/'static'/name).read_bytes(); self.send_response(200); self.send_header('Content-Type',{'html':'text/html','js':'application/javascript','css':'text/css','svg':'image/svg+xml','webmanifest':'application/manifest+json'}[name.rsplit('.',1)[-1]]+'; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
        with LOCK,db() as c:
            if path=='/api/status': return self.respond({'initialized':bool(setting(c,'password_hash')),'authenticated':self.authorized(c)})
            if not self.authorized(c): return self.respond({'error':'请登录'},401)
            if path=='/api/state':
                day=str(now(c).date()); tasks=[dict(r) for r in c.execute('SELECT * FROM tasks WHERE day=? ORDER BY start,id',(day,))]
                reports=[dict(r) for r in c.execute('SELECT * FROM reports ORDER BY period DESC LIMIT 12')]
                return self.respond({'day':day,'timezone':setting(c,'timezone'),'tasks':tasks,'reports':reports,'server_time':time.time()})
            if path=='/api/export':
                return self.respond({x:[dict(r) for r in c.execute('SELECT * FROM '+x)] for x in ('tasks','events','reports','delivery')})
            self.respond({'error':'未找到'},404)
    def do_POST(self):
        try:
            b=self.body(); path=self.path.split('?')[0]
            with LOCK,db() as c:
                if path=='/api/setup':
                    if setting(c,'password_hash'): return self.respond({'error':'已初始化'},403)
                    p=b.get('password','')
                    if len(p)<10: raise ValueError('密码至少 10 位')
                    salt=secrets.token_hex(16); c.execute('INSERT INTO settings VALUES(?,?),(?,?)',('password_salt',salt,'password_hash',encodepw(p,salt)))
                    return self.respond({'ok':True})
                if path=='/api/login':
                    if not secrets.compare_digest(encodepw(b.get('password',''),setting(c,'password_salt','00')),setting(c,'password_hash','!')): return self.respond({'error':'密码错误'},403)
                    token=secrets.token_urlsafe(32); c.execute('INSERT INTO sessions VALUES(?,?)',(token,time.time()+86400*30))
                    return self.respond({'ok':True},headers={'Set-Cookie':f'boss_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000'})
                if not self.authorized(c): return self.respond({'error':'请登录'},401)
                op=b.get('op_id','')
                if path in ('/api/task','/api/action','/api/morning'):
                    if not op or len(op)>100: raise ValueError('缺少操作编号')
                    if c.execute('SELECT 1 FROM events WHERE id=?',(op,)).fetchone(): return self.respond({'ok':True,'duplicate':True})
                if path=='/api/morning':
                    wake=str(b.get('wake',''))
                    datetime.strptime(wake,'%H:%M')
                    c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(op,None,'wake',stamp(),str(now(c).date())+' '+wake)); return self.respond({'ok':True})
                if path=='/api/task':
                    title=b.get('title','').strip(); category=b.get('category','产品'); minutes=int(b.get('minutes',25))
                    if not title or len(title)>80 or category not in ('产品','客户','自媒体','运动','家庭','休息') or not 1<=minutes<=480: raise ValueError('任务资料有误')
                    tid=str(uuid.uuid4()); c.execute('INSERT INTO tasks(id,day,title,category,description,start,deadline,estimate) VALUES(?,?,?,?,?,?,?,?)',(tid,str(now(c).date()),title,category,b.get('description',''),b.get('start',''),b.get('deadline',''),minutes*60))
                    c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(op,tid,'create',stamp(),'')); return self.respond({'ok':True})
                if path=='/api/action':
                    t=c.execute('SELECT * FROM tasks WHERE id=?',(b.get('id'),)).fetchone()
                    if not t: raise ValueError('任务不存在')
                    action=b.get('action'); detail=str(b.get('detail',''))[:1000]; ts=time.time(); focused=t['focused']; running=t['running_since']; status=t['status']; completed=t['completed']; evidence=t['evidence']
                    if action=='start':
                        if status in ('done','skipped'): raise ValueError('任务已经结束')
                        other=c.execute("SELECT id FROM tasks WHERE running_since IS NOT NULL AND id<>?",(t['id'],)).fetchone()
                        if other: raise ValueError('请先暂停当前任务')
                        if running is None: running=ts; status='running'
                    elif action in ('pause','done','skip'):
                        if running is not None: focused+=max(0,int(ts-running)); running=None
                        if status in ('done','skipped') and action!='pause': return self.respond({'ok':True,'duplicate':True})
                        status={'pause':'paused','done':'done','skip':'skipped'}[action]
                        if action=='done': completed=stamp(); evidence=detail
                    elif action=='adjust':
                        if not detail.strip(): raise ValueError('请填写调整原因')
                        c.execute('UPDATE tasks SET deadline=? WHERE id=?',(str(b.get('deadline','')),t['id']))
                    else: raise ValueError('未知操作')
                    c.execute('UPDATE tasks SET focused=?,running_since=?,status=?,completed=?,evidence=? WHERE id=?',(focused,running,status,completed,evidence,t['id']))
                    c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(op,t['id'],action,stamp(),detail)); return self.respond({'ok':True})
                if path=='/api/settings':
                    zone=b.get('timezone','Asia/Shanghai'); getzone(zone)
                    c.execute("INSERT OR REPLACE INTO settings VALUES('timezone',?)",(zone,)); return self.respond({'ok':True})
                if path=='/api/report':
                    kind=b.get('kind','daily'); period=b.get('period',str(now(c).date())); datetime.fromisoformat(period)
                    if kind not in ('daily','weekly'): raise ValueError('报告类型错误')
                    return self.respond({'content':report(c,kind,period,True)})
                if path=='/api/simulate':
                    kind=b.get('kind','daily'); period=b.get('period',str(now(c).date())); content=report(c,kind,period)
                    c.execute('INSERT INTO delivery VALUES(?,?,?,?,?,?)',(str(uuid.uuid4()),kind,period,'simulated','仅模拟，未发送邮件',stamp()))
                    return self.respond({'ok':True,'message':'模拟成功：没有发送真实邮件','content':content})
                self.respond({'error':'未找到'},404)
        except (ValueError,KeyError,TypeError,ZoneInfoNotFoundError) as e: self.respond({'error':str(e)},400)
        except Exception as e: print(type(e).__name__,str(e),flush=True); self.respond({'error':'服务器错误'},500)

if __name__=='__main__':
    init()
    print(f'正在监听 {HOST}:{PORT} ...',flush=True)
    server = ThreadingHTTPServer((HOST,PORT),Handler)
    threading.Thread(target=scheduler,daemon=True).start()
    print(f'监听成功：http://{HOST}:{PORT}/',flush=True)
    server.serve_forever()
