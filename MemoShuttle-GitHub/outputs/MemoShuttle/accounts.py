"""Авторизация и пересылка ограниченных по размеру сообщений в памяти."""
import base64
import asyncio, hashlib, json, os, re, secrets, sqlite3, time, unicodedata
from pathlib import Path
from aiohttp import web, WSMsgType
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

def norm(s):
    if not isinstance(s,str):
        raise ValueError
    s=unicodedata.normalize("NFC",s.strip())
    if not 1<=len(s)<=32 or not s.isprintable():
        raise ValueError
    return s.casefold()

def password(s):
    if not isinstance(s,str) or not 1<=len(s)<=32 or not s.isprintable():
        raise ValueError
    return s

def digest(s):
    return hashlib.sha256(s.encode()).digest()

def result(**data):
    return web.json_response(data,headers={"Cache-Control":"no-store"})

class Accounts:
    def __init__(self, path):
        self.db=sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS accounts
          (name TEXT PRIMARY KEY, hash TEXT NOT NULL, device BLOB UNIQUE NOT NULL,
           failures INTEGER DEFAULT 0, retry REAL DEFAULT 0)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS login_history
          (name TEXT PRIMARY KEY, device BLOB NOT NULL, display TEXT NOT NULL)""")
        self.hasher=PasswordHasher(time_cost=3,memory_cost=65536,parallelism=2)
        self.dummy=self.hasher.hash(secrets.token_hex(32))
        self.lock=asyncio.Lock()
        self.sessions={}
        self.online={}
        self.storage=set()
        self.fast=set()
        self.pipeline=set()
        self.viewers=set()
        self.deleters=set()
        self.views={}
        self.tickets={}
        self.sockets=set()
        self.recent=[]

    def limit(self):
        now=time.monotonic()
        self.recent=[t for t in self.recent if now-t<60]
        if len(self.recent)>=60:
            raise web.HTTPTooManyRequests()
        self.recent.append(now)

    def revoke(self,name):
        self.sessions={k:v for k,v in self.sessions.items() if v[0]!=name}

    async def api(self,r):
        action=r.match_info["action"]
        transport="application/octet-stream" if action=="write" else "application/json"
        if r.content_type!=transport or r.headers.get("Origin") not in (None,"https://memoshuttle.example.com"):
            raise web.HTTPForbidden()
        action=r.match_info["action"]
        if action in ("login","unlock"):
            self.limit()
            try:
                data=await r.json()
                name=norm(data["name"])
                pw=password(data["password"])
            except (TypeError,KeyError,ValueError):
                return result(error="Проверьте логин и пароль. Длина каждого от 1 до 32 символов.")
            async with self.lock:
                row=self.db.execute("SELECT hash,failures,retry FROM accounts WHERE name=?",(name,)).fetchone()
                if row and row[2]>time.time():
                    return result(error="Повторите через %d с." % (1+int(row[2]-time.time())))
                try:
                    valid=await asyncio.to_thread(self.hasher.verify,row[0] if row else self.dummy,pw)
                except VerifyMismatchError:
                    valid=False
                if not row or not valid:
                    delay=2
                    if row:
                        delay=min(300,2**min(9,row[1]+1))
                        with self.db:
                            self.db.execute("UPDATE accounts SET failures=failures+1,retry=? WHERE name=?",(time.time()+delay,name))
                    return result(error=f"Ошибка входа. Повторите через {delay} с.")
                with self.db:
                    self.db.execute("UPDATE accounts SET failures=0,retry=0 WHERE name=?",(name,))
                if action=="unlock":
                    device=self.db.execute("SELECT device FROM accounts WHERE name=?",(name,)).fetchone()[0]
                    if not isinstance(data.get("device"),str) or not secrets.compare_digest(device,digest(data["device"])):
                        return result(error="Этот профиль не принадлежит компьютеру.")
                    return result(ok=True)
                token=secrets.token_urlsafe(32)
                now=time.monotonic()
                self.sessions={k:v for k,v in self.sessions.items() if v[1]>now}
                self.sessions[digest(token)]=(name,now+3600)
                return result(token=token,name=name)
        key=digest(r.headers.get("Authorization","").removeprefix("Bearer "))
        if action=="redeem":
            item=self.tickets.pop(key,None)
            if not item or item[0]<time.monotonic():
                return result(error="Ссылка истекла. Откройте файл из бота ещё раз.")
            _,key,uid=item
        name,expiry=self.sessions.get(key,(None,0))
        if not name or expiry<=time.monotonic():
            return result(expired=True)
        if action in ("write","put","begin","ticket","redeem","list","thumb","view"):
            expiry=time.monotonic()+3600
            self.sessions[key]=(name,expiry)
        if action=="logout":
            self.sessions.pop(key,None)
            return result(ok=True)
        if action=="ticket":
            data=await r.json()
            if not isinstance(data,dict) or not re.fullmatch("[0-9a-f]{32}",str(data.get("id",""))):
                raise web.HTTPBadRequest()
            now=time.monotonic()
            self.tickets={k:v for k,v in self.tickets.items() if v[0]>now and v[1]!=key}
            ticket=secrets.token_urlsafe(32)
            self.tickets[digest(ticket)]=(now+120,key,data["id"])
            return result(ticket=ticket)
        if action not in ("check","list","begin","put","get","cancel","delete","read","write","thumb","redeem","view"):
            raise web.HTTPNotFound()
        device=self.online.get(name)
        if not device:
            return result(offline=True)
        ws,waiters=device
        if action=="delete" and ws not in self.deleters:
            return result(error="Для удаления обновите MemoShuttle на компьютере.")
        if action=="view":
            if ws not in self.pipeline:
                return result(error="Обновите клиент Windows.")
            return await self.open_view(r,key,device)
        if action=="redeem":
            return await self.export(r,name,key,uid,device)
        if action in ("write","read","thumb") and ws not in self.fast:
            return result(error="Подключите программу версии 7.")
        command={"op":"check"}
        if action!="check":
            if ws not in self.storage:
                return result(error="Запустите версию 6 на Windows.")
            try:
                if action=="write":
                    raw=await r.read()
                    if len(raw)>786432:
                        raise ValueError
                    payload=dict(id=r.headers.get("X-File"),pos=int(r.headers.get("X-Offset","")))
                    if ws not in self.pipeline:
                        payload["data"]=base64.b64encode(raw).decode()
                else:
                    payload=await r.json()
            except ValueError:
                return result(error="Ошибка данных.")
            if not isinstance(payload,dict) or self.online.get(name,(None,))[0] is not ws:
                return result(offline=True)
            if key not in self.sessions or expiry<=time.monotonic():
                return result(expired=True)
            if action=="delete":
                uid=payload.get("id")
                if not isinstance(uid,str) or not re.fullmatch("[0-9a-f]{32}",uid):
                    return result(error="Некорректный идентификатор файла.")
                payload={"id":uid}
            if action=="begin" and (type(payload.get("size")) is not int or not 0<payload["size"]<=2**31):
                return result(error="Выберите непустой файл до 2 ГБ.")
            command=dict(op="storage",action=action,owner=key.hex(),args=payload)
        if action=="write" and ws in self.pipeline:
            command.update(action="binary-write",raw=raw)
        info=await self.call(device,command)
        if key not in self.sessions or expiry<=time.monotonic():
            return result(expired=True)
        if info is None:
            return result(offline=True)
        if action=="delete" and info.get("deleted")==uid:
            for grants in (self.views,self.tickets):
                for handle,entry in list(grants.items()):
                    if entry[2]==uid and self.sessions.get(entry[1],(None,))[0]==name:
                        grants.pop(handle,None)
        if action=="list":
            info["fast"]=ws in self.fast
            info["pipeline"]=ws in self.pipeline
        if action=="read" and "data" in info:
            return web.Response(body=base64.b64decode(info["data"],validate=True),content_type="application/octet-stream",headers={"Cache-Control":"no-store"})
        return result(**info) if action=="check" else result(payload=info)

    async def open_view(self,r,key,device):
        data=await r.json()
        uid=data.get("id") if isinstance(data,dict) else None
        if not isinstance(uid,str) or not re.fullmatch('[a-f0-9]{32}',uid):
            raise web.HTTPBadRequest()
        async def ask(action):
            return await self.call(device,dict(op='storage',action=action,owner=key.hex(),args=dict(id=uid)))
        lite=device[0] in self.viewers and not data.get("original")
        if lite:
            info=await ask("view-info")
            if info and info.get("wait"):
                return result(wait=True)
            if not info or info.get("kind") not in ('image/jpeg','video/mp4'):
                lite=False
            else:
                mime,size=info["kind"],info["size"]
        if not lite:
            listing=await ask("list")
            file=next((x for x in (listing or {}).get("files",[]) if x['id']==uid),None)
            if not file:
                return result(error="Файл недоступен.")
            ext=file['title'].rpartition('.')[2].lower()
            mime={'jpg':'image/jpeg','jpeg':'image/jpeg','png':'image/png','gif':'image/gif',
                  'webp':'image/webp','heic':'image/heic','heif':'image/heif','avif':'image/avif',
                  'mov':'video/quicktime','mp4':'video/mp4','m4v':'video/mp4','webm':'video/webm',
                  'mkv':'video/x-matroska','avi':'video/x-msvideo'}.get(ext)
            size=file["size"]
        if not mime or type(size)!=int or not 0<size<=2147483648:
            return result(error="Просмотр недоступен.")
        now=time.monotonic()
        if self.sessions.get(key,(None,0))[1]<=now:
            return result(expired=True)
        self.views={k:v for k,v in self.views.items() if v[0]>now and v[1]!=key}
        handle=secrets.token_urlsafe(32)
        self.views[digest(handle)]=(now+3600,key,uid,mime,size,lite)
        return result(url="/view/"+handle,lite=lite,video=mime.startswith("video/"))

    async def stream_view(self,r):
        handle=digest(r.match_info["ticket"])
        entry=self.views.get(handle)
        if not entry:
            raise web.HTTPNotFound()
        until,key,uid,mime,size,lite=entry
        name,expiry=self.sessions.get(key,(None,0))
        device=self.online.get(name)
        def valid():
            return (time.monotonic()<min(until,expiry) and key in self.sessions
                    and self.online.get(name) is device and self.views.get(handle)==entry)
        if not device or not valid():
            raise web.HTTPNotFound()
        headers={"Accept-Ranges":"bytes","Content-Type":mime,"Cache-Control":"private, no-store",
                 "X-Content-Type-Options":"nosniff","Cross-Origin-Resource-Policy":"same-origin",
                 "Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'; sandbox"}
        start,end,status=0,size-1,200
        if "Range" in r.headers:
            try:
                span=r.http_range
                start=span.start or 0
                if start<0:
                    start=max(0,size+start)
                end=min(end,span.stop-1) if span.stop is not None else end
                if start>end or r.headers["Range"]=="bytes=-0":
                    raise ValueError
            except ValueError:
                raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range":f"bytes */{size}"})
            status=206
            headers["Content-Range"]=f"bytes {start}-{end}/{size}"
        headers["Content-Length"]=str(end-start+1)
        response=web.StreamResponse(status=status,headers=headers)
        await response.prepare(r)
        if r.method=="HEAD":
            return response
        step=131072 if lite else 786432
        try:
            for pos in range(start//step*step,end+1,step):
                if not valid() or not r.transport or r.transport.is_closing():
                    raise ConnectionError
                block=await self.call(device,dict(op="storage",action="view-read" if lite else "binary-read",
                                                   owner=key.hex(),args=dict(id=uid,pos=pos)))
                raw=(block or {}).get("raw",b"")
                if not valid() or len(raw)!=min(step,size-pos):
                    raise ConnectionError
                await response.write(raw[max(0,start-pos):end-pos+1])
            await response.write_eof()
        except (ConnectionError,TimeoutError):
            if r.transport:
                r.transport.close()
        return response

    async def direct(self,r):
        item=self.tickets.pop(digest(r.match_info["ticket"]),None)
        if not item or item[0]<=time.monotonic():
            raise web.HTTPGone()
        _,key,uid=item
        name,expiry=self.sessions.get(key,(None,0))
        device=self.online.get(name)
        if expiry<=time.monotonic() or not device:
            raise web.HTTPForbidden()
        return await self.export(r,name,key,uid,device)

    async def export(self,r,name,key,uid,device):
        # The single-use browser ticket authorizes just one object on one live connection.
        async def ask(action,**args):
            def valid():
                return self.online.get(name) is device and self.sessions.get(key,(None,0))[1]>time.monotonic()
            if not valid():
                raise web.HTTPForbidden()
            answer=await self.call(device,dict(op="storage",action=action,owner=key.hex(),args=args))
            if not valid() or not answer or "error" in answer:
                raise web.HTTPBadGateway()
            return answer
        files=(await ask("list"))["files"]
        file=next((x for x in files if x["id"]==uid),None)
        if not file or not 0<file["size"]<=2147483648:
            raise web.HTTPNotFound()
        fast=device[0] in self.fast
        step=786432 if fast else 196608
        response=web.StreamResponse(headers={"Content-Type":"application/octet-stream","Cache-Control":"no-store",
            "X-Title":base64.b64encode(file["title"].encode()).decode(),"X-Content-Type-Options":"nosniff","Content-Length":str(file["size"])})
        if r.method=="GET":
            from urllib.parse import quote
            response.headers["Content-Disposition"]="attachment; filename*=UTF-8''"+quote(file["title"],safe="")
            response.headers["Referrer-Policy"]="no-referrer"
        await response.prepare(r)
        binary=device[0] in self.pipeline
        pending={}
        positions=iter(range(0,file["size"],step))
        def enqueue():
            pos=next(positions,None)
            if pos is not None:
                op="binary-read" if binary else ("read" if fast else "get")
                pending[pos]=asyncio.create_task(ask(op,id=uid,pos=pos))
        try:
            for _ in range(4 if fast else 1):
                enqueue()
            while pending:
                pos=next(iter(pending))
                block=await pending.pop(pos)
                if self.online.get(name) is not device or self.sessions.get(key,(None,0))[1]<=time.monotonic():
                    raise web.HTTPForbidden()
                raw=block["raw"] if binary else base64.b64decode(block["data"],validate=True)
                if len(raw)!=min(step,file["size"]-pos):
                    raise ValueError
                enqueue()
                await response.write(raw)
                if self.sessions.get(key,(None,0))[1]>time.monotonic():
                    self.sessions[key]=(name,time.monotonic()+3600)
            await response.write_eof()
        except (ConnectionError,web.HTTPException,ValueError,KeyError):
            if r.transport:
                r.transport.close()
        finally:
            for task in pending.values():
                task.cancel()
            await asyncio.gather(*pending.values(),return_exceptions=True)
        return response

    async def call(self,device,command):
        ws,waiters=device
        if len(waiters)>=10:
            return None
        tag=secrets.token_hex(16)
        fut=asyncio.get_running_loop().create_future()
        waiters[tag]=fut
        try:
            async with asyncio.timeout(90):
                if "raw" in command:
                    raw=command.pop("raw")
                    head=json.dumps(dict(command,tag=tag)).encode()
                    await ws.send_bytes(head+b"\n"+raw)
                else:
                    await ws.send_json(dict(command,tag=tag))
                info=await fut
            return info
        except (ConnectionError,TimeoutError):
            return None
        finally:
            waiters.pop(tag,None)

    async def device(self,r):
        if r.headers.get("Origin") or len(self.sockets)>=32:
            raise web.HTTPForbidden()
        ws=web.WebSocketResponse(max_msg_size=1200000,compress=False,heartbeat=90,timeout=3)
        self.sockets.add(ws)
        name=None
        try:
            await ws.prepare(r)
            msg=await ws.receive_json(timeout=12)
            name=norm(msg["name"])
            secret=msg["key"]
            if not re.fullmatch("[a-f0-9]{64}",secret):
                raise ValueError
            key=digest(secret)
            async with self.lock:
                # Resolve by the existing device credential if a rename reply was lost.
                current=self.db.execute("SELECT name FROM accounts WHERE device=?",(key,)).fetchone()
                if current and msg.get("profile_sync") is True:
                    name=current[0]
                alias=self.db.execute("SELECT device,display FROM login_history WHERE name=?",(name,)).fetchone()
                display=alias[1] if alias else msg["name"].strip()
                row=self.db.execute("SELECT device FROM accounts WHERE name=?",(name,)).fetchone()
                if not row and not alias and not current and msg.get("register"):
                    self.limit()
                    pw=password(msg["register"])
                    hashed=await asyncio.to_thread(self.hasher.hash,pw)
                    with self.db:
                        self.db.execute("INSERT INTO accounts(name,hash,device) VALUES(?,?,?)",(name,hashed,key))
                elif not row or not secrets.compare_digest(key,row[0]):
                    await ws.send_json({"error":"Логин занят другим устройством или ключ не подходит."})
                    return ws
            old=self.online.get(name)
            waiters={}
            self.online[name]=(ws,waiters)
            if msg.get("delete_media") is True:
                self.deleters.add(ws)
            if msg.get("version")==9:
                self.viewers.add(ws)
            if msg.get("version") in (8,9):
                self.pipeline.add(ws)
            if msg.get("version") in (7,8,9):
                self.fast.add(ws)
            if msg.get("version") in (6,7,8,9):
                self.storage.add(ws)
            if old:
                await old[0].close()
            await ws.send_json({"op":"connected","name":display})
            async for frame in ws:
                if self.online.get(name,(None,))[0] is not ws:
                    break
                if frame.type==WSMsgType.BINARY and ws in self.pipeline:
                    tag=frame.data[:32].decode("ascii")
                    fut=waiters.get(tag)
                    if fut and not fut.done():
                        fut.set_result({"raw":frame.data[32:]})
                    continue
                if frame.type!=WSMsgType.TEXT:
                    break
                data=json.loads(frame.data)
                op=data["op"]
                if op=="storage-result":
                    fut=waiters.get(data["tag"])
                    if fut and not fut.done() and isinstance(data["payload"],dict):
                        fut.set_result(data["payload"])
                elif op=="reply":
                    fut=waiters.get(data["tag"])
                    if fut and not fut.done():
                        gb,free=data["gb"],data["free"]
                        if type(gb)!=int or type(free)!=int or not 1<=gb<=1000000 or not 0<=free<=gb:
                            raise ValueError
                        fut.set_result(dict(gb=gb,free=free))
                elif op=="credentials":
                    try:
                        new=norm(data["name"])
                        label=unicodedata.normalize("NFC",data["name"].strip())
                        pw=password(data["password"]) if "password" in data else None
                        self.limit()
                    except (KeyError,ValueError,TypeError,web.HTTPTooManyRequests):
                        await ws.send_json(dict(op=op,error="Проверьте данные или повторите через минуту."))
                        continue
                    async with self.lock:
                        taken=self.db.execute("SELECT device FROM accounts WHERE name=? UNION ALL SELECT device FROM login_history WHERE name=?",(new,new)).fetchall()
                        if any(v[0]!=key for v in taken):
                            await ws.send_json(dict(op=op,error="Логин занят. Выберите другой."))
                            continue
                        hashed=await asyncio.to_thread(self.hasher.hash,pw) if pw else None
                        if self.online.get(name,(None,))[0] is not ws:
                            break
                        with self.db:
                            self.db.execute("INSERT OR IGNORE INTO login_history VALUES(?,?,?)",(name,key,display))
                            self.db.execute("INSERT OR REPLACE INTO login_history VALUES(?,?,?)",(new,key,label))
                            changed=self.db.execute("UPDATE accounts SET name=?, hash=COALESCE(?,hash),failures=0,retry=0 WHERE name=? AND device=?",(new,hashed,name,key))
                            if changed.rowcount!=1:
                                raise ValueError
                        self.revoke(name)
                        self.online[new]=self.online.pop(name)
                        name,display=new,label
                    await ws.send_json(dict(op=op,name=display))
                elif op in ("revoke","password"):
                    async with self.lock:
                        if op=="password":
                            self.limit()
                            hashed=await asyncio.to_thread(self.hasher.hash,password(data["password"]))
                            with self.db:
                                self.db.execute("UPDATE accounts SET hash=?, failures=0,retry=0 WHERE name=?",(hashed,name))
                        self.revoke(name)
                    await ws.send_json({"op":op})
                elif op=="beat":
                    await ws.send_json({"op":"alive"})
                else:
                    break
        except (ValueError,TypeError,KeyError,AttributeError,ConnectionError,TimeoutError,sqlite3.IntegrityError,web.HTTPTooManyRequests):
            if ws.prepared and not ws.closed:
                await ws.send_json({"error":"Проверьте данные или повторите позже."})
        finally:
            self.viewers.discard(ws)
            self.deleters.discard(ws)
            self.pipeline.discard(ws)
            self.fast.discard(ws)
            self.storage.discard(ws)
            self.sockets.discard(ws)
            if self.online.get(name,(None,))[0] is ws:
                for fut in self.online.pop(name)[1].values():
                    if not fut.done():
                        fut.set_exception(ConnectionError())
            if ws.prepared:
                await ws.close()
        return ws

    async def stop(self,app):
        await asyncio.gather(*(ws.close() for ws in list(self.sockets) if ws.prepared))

    def install(self,app):
        app.router.add_get("/download/{ticket}",self.direct,allow_head=False)
        app.router.add_get("/view/{ticket}",self.stream_view)
        app.router.add_post("/api/{action}",self.api)
        app.router.add_get("/device",self.device,allow_head=False)
        app.on_shutdown.append(self.stop)
