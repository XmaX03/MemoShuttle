import os, sys, json, shutil, secrets, threading, queue, time, ctypes
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import subprocess, sqlite3, tempfile, contextlib, random
BASE=Path(__file__).resolve().parent
WIN=os.name=="nt"
sys.path.insert(0,str(BASE))
sys.path.insert(0,str(Path(__file__).resolve().parent/"vendor"))
import websocket, select
from vault import Vault, location
from relocate import relocate, target

URL="wss://memoshuttle.example.com/device"
events=queue.Queue()
commands=queue.Queue()

def pretty(n):
    for unit in ("Б","КБ","МБ","ГБ"):
        if n<1024 or unit=="ГБ":
            return f"{n:.2f}".rstrip("0").rstrip(".").replace(".",",")+" "+unit
        n/=1024

def protect(raw,encrypt):
    if not WIN: return raw
    # Windows DPAPI binds the device credential to the current Windows user.
    class Blob(ctypes.Structure):
        _fields_=[("size",ctypes.c_uint32),("data",ctypes.c_void_p)]
    buf=ctypes.create_string_buffer(raw)
    src=Blob(len(raw),ctypes.addressof(buf))
    dst=Blob()
    dll=ctypes.windll.crypt32
    fn=dll.CryptProtectData if encrypt else dll.CryptUnprotectData
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dst.data,dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))

def store(path,info):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(protect(json.dumps(info).encode(),True))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)

def run(info,pw,path,stop,commands,events):
    try:
        worker(info,pw,path,stop,commands,events)
    finally:
        events.put(("stopped",""))

def worker(info,pw,path,stop,commands,events):
    try:
        vault=Vault(location(info),info["gb"])
    except Exception as exc:
        events.put(("error","Нет доступа к хранилищу · "+type(exc).__name__))
        return
    while not stop.is_set():
        ws=None
        try:
            events.put(("connecting","Устанавливаем соединение…"))
            ws=websocket.create_connection(URL,timeout=18,sslopt={"ca_certs":str(BASE/"cacert.pem")},suppress_origin=True,redirect_limit=0)
            if stop.is_set(): break
            ws.settimeout(100)
            def send(**data):
                ws.send(json.dumps(data))
            send(name=info["name"],key=info["key"],register=pw,version=9,profile_sync=True,delete_media=True)
            message=json.loads(ws.recv())
            if "error" in message:
                events.put(("error",message["error"]))
                return
            if message.get("op")!="connected":
                raise ValueError
            pw=None
            info["registered"]=True
            info["name"]=message.get("name",info["name"])
            store(path,info)
            events.put(("online",dict(info)))
            events.put(("stats",vault.usage()))
            next_beat=time.monotonic()+6
            last=time.monotonic()
            while not stop.is_set():
                if time.monotonic()-last>90: raise TimeoutError
                try:
                    cmd=commands.get_nowait()
                    if cmd["op"]=="local-limit":
                        info["gb"]=cmd["gb"]
                        vault.limit=cmd["gb"]*2**30
                        events.put(("stats",vault.usage()))
                    else:send(**cmd)
                    cmd.clear()
                except queue.Empty:
                    pass
                if time.monotonic()>=next_beat:
                    send(op="beat")
                    events.put(("stats",vault.usage()))
                    next_beat=time.monotonic()+6
                if not getattr(ws.sock,"pending",lambda:0)() and not select.select([ws.sock],[],[],0.25)[0]:
                    continue
                frame=ws.recv()
                last=time.monotonic()
                if isinstance(frame,bytes):
                    head,raw=frame.split(b"\n",1)
                    data=json.loads(head)
                    data["args"]["raw"]=raw
                else:
                    data=json.loads(frame)
                op=data.get("op")
                if op=="check":
                    send(op="reply",tag=data["tag"],gb=info["gb"],free=vault.usage()[1]//2**30)
                elif op=="storage":
                    answer=vault.execute(data["action"],data["owner"],data["args"])
                    if "raw" in answer:
                        ws.send_binary(data["tag"].encode("ascii")+answer["raw"])
                    else:
                        send(op="storage-result",tag=data["tag"],payload=answer)
                    if data["action"]=="list":
                        events.put(("status",time.strftime("%H:%M:%S")+" · Запрос телефона получен"))
                    if data["action"] in ("put","write","binary-write") and "received" in answer:
                        events.put(("status","Записано: "+pretty(answer["received"])))
                    if data["action"] in ("begin","cancel","delete","list","binary-write","write","put"):
                        events.put(("stats",vault.usage()))
                elif op=="credentials":
                    if "error" in data:
                        events.put(("credential-error",data["error"]))
                    else:
                        info["name"]=data["name"]
                        store(path,info)
                        events.put(("renamed",info["name"]))
                elif op in ("password","revoke"):
                    events.put(("done","Телефоны отключены" if op=="revoke" else "Пароль изменён. Телефоны отключены"))
                elif op!="alive":
                    raise ValueError
        except Exception as exc:
            events.put(("retry","Нет связи. Повтор через 5 с · "+type(exc).__name__))
        finally:
            if ws:
                try: ws.close(timeout=1)
                except Exception: pass
        stop.wait(5)
    vault.db.close()

BG="#100e19"
CARD="#201b31"
INK="#faf8ff"
MUTE="#b4abc9"
SUN="#ffda3a"
FONT="Segoe UI" if WIN else "DejaVu Sans"

def profile_path():
    root=Path(os.environ["LOCALAPPDATA"]) if WIN else Path.home()/".local"/"share"
    return root/"MemoShuttle"/"device.bin"

def get_stats(info):
    storepath=location(info)/"storage.sqlite3"
    used=reserved=count=0
    if storepath.exists():
        with contextlib.closing(sqlite3.connect(storepath.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            used,reserved,count=db.execute("SELECT coalesce(sum(CASE WHEN owner IS NULL THEN size ELSE 0 END),0),coalesce(sum(size),0),count(*) FROM files").fetchone()
    return used,max(0,min(info["gb"]*2**30-reserved,shutil.disk_usage(info["disk"]).free-32*2**20)),count

class Desktop:
    manager=None
    def __init__(self,root,path):
        self.root=root
        self.path=path
        self.info=json.loads(protect(path.read_bytes(),False)) if path and path.exists() else {}
        self.registered=self.info.get("registered",False)
        self.moving=False
        self.pending_folder=None
        self.mode="home" if self.registered else "setup"
        self.state="idle"
        self.running=False
        self.note=""
        self.used=self.free=self.count=0
        self.job=None
        root.title("MemoShuttle")
        root.resizable(False,False)
        root.configure(bg=BG)
        self.icon=tk.PhotoImage(file=str(BASE/"mark.png"))
        self.sky=tk.PhotoImage(file=str(BASE/"sky.png"))
        root.iconphoto(True,self.icon.subsample(4))
        self.c=tk.Canvas(root,width=784,height=516,bg=BG,highlightthickness=0)
        self.c.pack()
        self.controls=[]
        self.drive=tk.StringVar(value=self.info.get("disk","C:\\" if WIN else str(Path.home())))
        if not self.registered:
            self.drive.set(self.info.get("folder",str(Path.home()/"MemoShuttle Storage")))
        self.name=tk.StringVar(value=self.info.get("name",""))
        self.quota=tk.StringVar(value=str(self.info.get("gb",5)))
        self.password=tk.StringVar()
        self.confirm=tk.StringVar()
        self.check()
        self.draw()
        root.protocol("WM_DELETE_WINDOW",self.quit)
        root.bind("<Escape>",lambda e:self.switch("home") if self.registered else None)
        root.bind("<Return>",lambda e:self.primary())
        root.after(100,self.poll)

    def check(self):
        if self.registered:
            try: self.used,self.free,self.count=get_stats(self.info)
            except Exception: self.note="Проверьте доступность диска."

    def text(self,x,y,value,size=14,color=INK,bold=False,anchor="w",**opts):
        return self.c.create_text(x,y,text=value,font=(FONT,-size,"bold" if bold else "normal"),anchor=anchor,fill=color,**opts)

    def box(self,x,y,w,h,fill,r=12):
        return self.c.create_polygon(x+r,y,x+w-r,y,x+w,y,x+w,y+r,x+w,y+h-r,x+w,y+h,x+w-r,y+h,x+r,y+h,x,y+h,x,y+h-r,x,y+r,x,y,smooth=True,fill=fill)

    def button(self,x,y,w,h,title,action,main=False,enabled=True):
        col=(SUN if main else CARD) if enabled else "#1b1924"
        fg=("#17111a" if main else INK) if enabled else "#817a91"
        b=tk.Canvas(self.c,width=w,height=h,highlightthickness=0,bg=BG,cursor="hand2" if enabled else "",takefocus=enabled)
        r=12
        shape=b.create_polygon(r,0,w-r,0,w,0,w,r,w,h-r,w,h,w-r,h,r,h,0,h,0,h-r,0,r,0,0,smooth=True,fill=col)
        b.create_text(w//2,h//2,text=title,font=(FONT,-14,"bold"),fill=fg)
        if enabled:
            for event in ("<Enter>","<FocusIn>"):
                b.bind(event,lambda e:b.itemconfigure(shape,fill="#ffe879" if main else "#3a2a57"))
            for event in ("<Leave>","<FocusOut>"):
                b.bind(event,lambda e:b.itemconfigure(shape,fill=col))
            b.bind("<Button-1>",lambda e:action())
            b.bind("<space>",lambda e:action())
            b.bind("<Return>",lambda e:(action(),"break")[1])
        self.place(b,x,y,w,h)

    def place(self,b,x,y,w,h):
        self.controls.append(b)
        self.c.create_window(x,y,window=b,width=w,height=h,anchor="nw")

    def field(self,x,y,w,label,var,masked=False):
        self.text(x,y,label,13,MUTE)
        self.box(x,y+15,w,41,CARD,9)
        e=tk.Entry(self.c,textvariable=var,show="•" if masked else "",font=(FONT,-15),bg=CARD,fg=INK,insertbackground=SUN,relief="flat",highlightthickness=0,selectbackground="#6640a5")
        self.place(e,x+10,y+20,w-20,31)
        return e

    def summary(self):
        c=self.c
        c.delete("summary")
        def txt(x,y,s,size=14,color=INK,bold=False,anchor="center"):
            self.text(x,y,s,size,color,bold,anchor,tags="summary")
        limit=self.info.get("gb",5)*2**30
        ratio=min(1,self.used/limit)
        if self.registered:
            txt(158,319,self.info["name"][:26]+("…" if len(self.info["name"])>26 else ""),16,INK,True)
            txt(25,368,"Занято",13,MUTE,False,"w")
            txt(290,368,pretty(self.used)+" / "+pretty(limit),13,INK,True,"e")
            c.create_line(28,391,288,391,fill="#493366",width=8,capstyle="round",tags="summary")
            if ratio:c.create_line(28,391,28+ratio*260,391,fill=SUN,width=8,capstyle="round",tags="summary")
            txt(25,423,"Доступно",13,MUTE,False,"w")
            txt(290,423,pretty(self.free),14,INK,True,"e")
            txt(158,480,"Файлов в хранилище · "+str(self.count),13,MUTE)
        else:
            txt(158,338,"Личное хранилище",20,INK,True)
            txt(158,378,"Файлы остаются на вашем ПК.",14,MUTE)
            txt(158,401,"Доступ с телефона через Telegram.",14,MUTE)
            txt(158,470,"До 2 ГБ на файл",13,SUN,True)
        labels={"idle":("Не подключено",MUTE),"online":("На связи","#7be4ba"),"retry":("Повтор подключения",SUN),"connecting":("Подключение…",SUN),"stopping":("Отключение…",MUTE)}
        label,color=labels[self.state]
        c.create_oval(351,34,359,42,fill=color,outline="",tags="summary")
        txt(369,38,label,14,color,True,"w")
        self.text(351,474,self.note,13,"#d4c8eb",False,"w",width=398,tags="summary")

    def draw(self):
        for widget in self.controls: widget.destroy()
        self.controls.clear()
        c=self.c
        c.delete("all")
        c.create_image(0,0,image=self.sky,anchor="nw")
        logo=self.text(25,39,"Memo",24,INK,True)
        self.text(c.bbox(logo)[2]-2,39,"Shuttle",24,SUN,True)
        c.create_image(158,184,image=self.icon)
        for x,y in [(31,131),(282,200),(248,66),(64,299)]:
            c.create_polygon(x-5,y,x-1,y-1,x,y-7,x+1,y-1,x+5,y,x+1,y+1,x,y+7,x-1,y+1,fill=SUN)
        c.create_line(316,0,316,516,fill="#2e2443")
        mode=self.mode
        online=self.state=="online"
        if mode=="setup":
            if self.manager:self.button(620,18,129,37,"Назад",self.manager.menu,False,not self.running)
            self.text(351,81,"Создать хранилище",25,INK,True)
            self.field(351,126,398,"Логин",self.name)
            self.field(351,205,398,"Пароль · от 1 до 32 символов",self.password,True)
            self.button(351,293,210,40,"Выбрать папку…",self.choose,False,not self.running)
            self.field(578,278,171,"Лимит, ГБ",self.quota)
            self.pathline(Path(self.drive.get()),342)
            self.button(351,404,398,45,"Создать и подключить" if not self.running else "Отменить",self.primary,True)
        elif mode=="home":
            self.text(351,82,"Моё хранилище",25,INK,True)
            self.text(351,120,"Путь к базе с файлами",13,MUTE)
            self.pathline(location(self.info),135)
            self.button(351,202,398,47,"Отключиться" if self.running else "Подключиться",self.primary,True,self.state!="stopping" and not self.moving)
            self.button(351,261,191,42,"Открыть папку",self.folder,False,not self.moving)
            self.button(554,261,195,42,"Сменить папку",self.choose,False,not self.moving and (not self.running or online))
            self.button(351,315,398,42,"Изменить лимит",lambda:self.switch("quota"),False,not self.moving and (not self.running or online))
            self.button(351,369,398,42,"Логин, пароль и телефоны",lambda:self.switch("security"),False,online and not self.moving)
            if self.manager and not self.moving:
                self.button(351,420,244,36,"Сменить профиль",self.manager.menu,False,not self.pending_folder)
                self.button(607,420,142,36,"Выйти",lambda:self.manager.menu(True),False,not self.pending_folder)
            else:
                self.text(351,432,"Не закрывайте программу во время копирования." if self.moving else ("Для доступа с телефона оставьте окно открытым." if online else "Чтобы изменить данные входа, подключитесь."),13,MUTE)
        elif mode=="security":
            self.text(351,79,"Данные входа",24,INK,True)
            self.field(351,120,398,"Логин",self.name)
            self.field(351,190,398,"Новый пароль · оставьте пустым, чтобы сохранить старый",self.password,True)
            self.field(351,260,398,"Повторите новый пароль",self.confirm,True)
            self.button(351,333,398,45,"Сохранить изменения",self.primary,True,online)
            self.button(351,390,265,43,"Отключить все телефоны",self.revoke,False,online)
            self.button(628,390,121,43,"Назад",lambda:self.switch("home"))
        else:
            self.text(351,98,"Объём хранилища",25,INK,True)
            self.field(351,163,398,"Лимит, ГБ",self.quota)
            self.text(351,267,"Лимит можно увеличить или уменьшить. Файлы останутся на прежнем диске.",14,MUTE,width=390)
            self.button(351,322,398,48,"Сохранить лимит",self.primary,True)
            self.button(351,386,398,42,"Назад",lambda:self.switch("home"))
        self.summary()

    def pathline(self,path,y):
        txt=tk.Text(self.c,font=(FONT,-13),wrap="char",fg=INK,bg=CARD,relief="flat",padx=6,pady=4,highlightthickness=0,selectbackground="#6540a3")
        bar=ttk.Scrollbar(self.c,orient="vertical",command=txt.yview)
        txt.configure(yscrollcommand=bar.set)
        txt.insert("1.0",str(path/"storage.sqlite3"))
        txt.configure(state="disabled")
        self.place(txt,351,y,382,54)
        self.place(bar,733,y,16,54)

    def choose(self):
        if self.moving:return
        folder=filedialog.askdirectory(parent=self.root,title="Выберите пустую папку или создайте новую",mustexist=False)
        if not folder:return
        try:
            dest=Path(folder).resolve()
            if self.manager:self.manager.guard(self.path,dest)
            if dest.exists():target(dest)
            if not self.registered:
                self.drive.set(str(dest));self.draw();return
            if location(self.info).resolve() in dest.parents:
                raise ValueError("Выберите папку вне старого хранилища.")
            if not messagebox.askyesno("Сменить папку",f"Скопировать базу в папку?\n{dest}\n\nСвязь с телефоном прервётся. Дождитесь окончания загрузок. После проверки новая папка станет основной. Старая копия останется на диске.",parent=self.root):return
            dest.mkdir(parents=True,exist_ok=True)
            self.pending_folder=dest
            if self.running:self.primary()
            else:self.move()
        except ValueError as exc:self.say(str(exc))
        except OSError:self.say("Нет доступа к папке. Проверьте права на запись.")

    def move(self):
        dest=self.pending_folder;self.pending_folder=None
        self.moving=True;self.note="Копируем хранилище…";self.draw()
        q=queue.Queue()
        def copy():
            try:
                changed=relocate(self.path,self.info,dest,store,lambda p:q.put(("percent",p)))
                q.put(("success",changed))
            except ValueError as exc:q.put(("failure",str(exc)))
            except Exception:q.put(("failure","Не удалось сменить папку. Исходная база сохранена."))
        def tick():
            while not q.empty():
                kind,data=q.get()
                if kind=="percent":
                    self.say(f"Копирование · {data}%" if data<100 else "Проверяем целостность базы…")
                else:
                    self.moving=False
                    if kind=="success":
                        self.info=data;self.drive.set(data["disk"]);self.check()
                        self.note="Папка изменена. Нажмите «Подключиться»."
                    else:self.note=data
                    self.draw();return
            self.root.after(150,tick)
        threading.Thread(target=copy,daemon=True).start()
        tick()

    def switch(self,mode):
        if self.moving:return
        self.name.set(self.info.get("name",""))
        self.note=""
        self.password.set("")
        self.confirm.set("")
        self.mode=mode
        self.quota.set(str(self.info.get("gb",5)))
        self.draw()

    def say(self,s):
        self.note=s
        self.summary()

    def folder(self):
        folder=location(self.info)
        try:
            if not folder.is_dir():raise OSError
            if WIN:os.startfile(str(folder))
            else:subprocess.Popen(["xdg-open",str(folder)])
        except OSError:self.say("Не удалось открыть папку. Проверьте диск.")

    def revoke(self):
        if self.state=="online" and messagebox.askyesno("MemoShuttle","Завершить все сеансы на телефонах?",parent=self.root):
            self.commands.put({"op":"revoke"})
            self.say("Ожидаем подтверждения…")

    def primary(self):
        if self.manager and self.manager.active is not self:return
        if self.moving or self.state=="stopping":return
        if self.mode=="security":
            if self.state!="online":return
            user=self.name.get().strip()
            pw=self.password.get()
            if not 1<=len(user)<=32 or not user.isprintable():return self.say("Введите логин от 1 до 32 символов.")
            if pw and (len(pw)>32 or not pw.isprintable()):return self.say("Пароль должен содержать от 1 до 32 символов.")
            if pw!=self.confirm.get():return self.say("Пароли не совпадают.")
            if user==self.info["name"] and not pw:return self.say("Измените логин или введите новый пароль.")
            if messagebox.askyesno("MemoShuttle","Сохранить данные и отключить все телефоны?",parent=self.root):
                cmd=dict(op="credentials",name=user)
                if pw:cmd["password"]=pw
                self.commands.put(cmd)
                self.password.set("");self.confirm.set("")
                self.say("Ожидаем подтверждения…")
            return
        if self.running and self.mode!="quota":
            self.stop.set()
            self.state="stopping"
            self.note="Завершаем соединение…"
            self.draw()
            return
        try:
            limit=int(self.quota.get())
            disk=self.drive.get()
            if not self.registered:
                folder=Path(disk)
                if self.manager:
                    try:self.manager.guard(self.path,folder.resolve())
                    except ValueError as exc:return self.say(str(exc))
                folder.mkdir(parents=True,exist_ok=True)
                if self.info.get("folder")!=disk or not (folder/"storage.sqlite3").exists():
                    try:target(folder)
                    except ValueError as exc:return self.say(str(exc))
            if not 1<=limit<=1000000:raise ValueError
            if not self.registered or self.mode=="quota":
                if self.registered:
                    with contextlib.closing(sqlite3.connect(location(self.info)/"storage.sqlite3")) as db:
                        booked=db.execute("SELECT coalesce(sum(size),0) FROM files").fetchone()[0]
                    if limit*2**30<booked:return self.say("Лимит меньше объёма уже занятых данных.")
                if limit*2**30>self.used+shutil.disk_usage(disk).free:raise ValueError
            if self.mode=="quota":
                changed=dict(self.info,gb=limit)
                store(self.path,changed)
                self.info=changed
                if self.running:self.commands.put({"op":"local-limit","gb":limit})
                self.check();self.switch("home");self.say("Лимит сохранён.")
                return
            pw=None
            if not self.registered:
                user=self.name.get().strip()
                pw=self.password.get()
                if not all(1<=len(s)<=32 and s.isprintable() for s in (user,pw)):
                    return self.say("Логин и пароль должны содержать от 1 до 32 символов.")
                if self.info.get("name")!=user:self.info={}
                self.info.update(name=user,gb=limit,disk=disk,folder=disk)
                self.info.setdefault("key",secrets.token_hex(32))
                store(self.path,self.info)
            elif not (location(self.info)/"storage.sqlite3").is_file():
                return self.say("База не найдена. Проверьте выбранный диск.")
        except ValueError:return self.say("Проверьте лимит в ГБ и свободное место.")
        except (OSError,sqlite3.Error):return self.say("Проверьте доступ к диску и папке профиля.")
        self.stop=threading.Event()
        self.events,self.commands=queue.Queue(),queue.Queue()
        self.running=True
        self.state="connecting"
        self.note="Подключаемся к серверу…"
        self.password.set("")
        self.draw()
        self.job=threading.Thread(target=run,args=(dict(self.info),pw,self.path,self.stop,self.commands,self.events),daemon=True)
        self.job.start()

    def poll(self):
        redraw=False
        if self.running and not self.events.empty():
            while not self.events.empty():
                kind,data=self.events.get()
                if kind=="stats":self.used,self.free,self.count=data
                elif kind=="online":
                    self.info=data;self.registered=True
                    self.name.set(data["name"]);self.drive.set(data["disk"])
                    self.state="online";self.mode="home";self.note="Подключено. Откройте MemoShuttle в Telegram."
                    redraw=True
                elif kind=="renamed":
                    self.info["name"]=data;self.name.set(data)
                    self.note="Данные сохранены. На телефоне войдите заново."
                    self.mode="home";redraw=True
                elif kind=="stopped":
                    self.running=False
                    if self.state=="stopping":self.note="Отключено."
                    self.state="idle";redraw=True
                elif kind in ("retry","connecting"):
                    self.state=kind;self.note=data;redraw=True
                else:self.note=data
            if self.manager and self.manager.active is not self and not self.running:
                self.state="idle"
            if self.pending_folder and not self.running:self.move()
            elif redraw:self.draw()
            else:self.summary()
        self.root.after(200,self.poll)

    def quit(self):
        if self.moving:return self.say("Дождитесь окончания проверки базы.")
        if self.running:
            if not messagebox.askyesno("MemoShuttle","Закрыть программу? Доступ к файлам с телефона приостановится.",parent=self.root):return
            self.stop.set()
        self.root.destroy()

def unlock(user,pw,key):
    import http.client, ssl
    from urllib.parse import urlsplit
    url=urlsplit(URL)
    if url.scheme=="wss":
        conn=http.client.HTTPSConnection(url.netloc,timeout=18,context=ssl.create_default_context(cafile=str(BASE/"cacert.pem")))
    elif url.hostname in ("localhost","127.0.0.1"):
        conn=http.client.HTTPConnection(url.netloc,timeout=10)
    else: raise ValueError()
    try:
        conn.request("POST","/api/unlock",json.dumps(dict(name=user,password=pw,device=key)),{"Content-Type":"application/json"})
        response=conn.getresponse()
        if response.status==429:return "Слишком много попыток. Попробуйте позже."
        data=json.loads(response.read(4096))
        if response.status==200 and data.get("ok") is True:return ""
        return data.get("error") or "Вход отклонён."
    finally:conn.close()

class Profiles(Desktop):
    def __init__(self,root,path):
        self.paths=[path]+[path.with_name(f"device-{n:02}.bin") for n in range(2,11)]
        self.windows={}
        self.active=None
        self.busy=False
        super().__init__(root,None)
        self.menu()

    def records(self):
        for path in self.paths:
            if path.exists():
                yield path,json.loads(protect(path.read_bytes(),False))

    def guard(self,slot,dest):
        for path,info in self.records():
            if path==slot:continue
            other=location(info).resolve()
            if other==dest or other in dest.parents or dest in other.parents:
                raise ValueError("Выберите отдельную папку вне других хранилищ.")

    def menu(self,logout=False):
        d=self.active
        if d:
            if d.moving or d.pending_folder or (not d.registered and d.running):return
            if logout and d.running:
                d.stop.set()
                d.state="stopping"
            d.password.set("");d.confirm.set("")
            d.c.pack_forget()
        self.active=None
        self.root.protocol("WM_DELETE_WINDOW",self.quit)
        self.root.bind("<Return>",lambda e:self.primary())
        self.root.bind("<Escape>",lambda e:None)
        self.name.set("");self.password.set("")
        self.c.pack()
        self.draw()

    def draw(self):
        for widget in self.controls:widget.destroy()
        self.controls.clear()
        c=self.c
        c.delete("all")
        c.create_image(0,0,image=self.sky,anchor="nw")
        c.create_image(158,184,image=self.icon)
        c.create_line(316,0,316,516,fill="#2e2443")
        self.text(158,335,"MemoShuttle",26,SUN,True,"center")
        self.text(158,377,"До 2 ГБ на файл",15,MUTE,False,"center")
        self.text(351,61,"Вход в хранилище",25,INK,True)
        field=self.field(351,116,398,"Логин",self.name)
        self.field(351,199,398,"Пароль",self.password,True)
        self.button(351,282,398,45,"Войти и подключить",self.primary,True)
        self.button(351,341,398,44,"Создать новый профиль",self.create)
        self.text(351,412,"После закрытия программы все профили отключатся.",13,MUTE,width=393)
        self.say("")
        self.summary()
        field.focus_set()

    def say(self,s):
        self.c.delete("notice")
        self.text(351,468,s,14,SUN,width=395,tags="notice")

    def summary(self):
        if self.active:return
        self.c.delete("counter")
        try:n=sum(bool(i.get("registered")) for _,i in self.records())
        except Exception:n="?"
        online=sum(d.state=="online" for d in self.windows.values())
        self.text(158,455,f"Занято мест · {n} из 10",15,INK,True,"center",tags="counter")
        self.text(158,483,f"На связи · {online}",14,MUTE,False,"center",tags="counter")

    def poll(self):
        self.summary()
        self.root.after(1000,self.poll)

    def show(self,path,new=False):
        d=self.windows.get(path)
        if d is None:
            d=Desktop(self.root,path)
            self.windows[path]=d
            d.manager=self
        self.c.pack_forget()
        self.active=d
        d.c.pack()
        self.root.protocol("WM_DELETE_WINDOW",self.quit)
        self.root.bind("<Escape>",lambda e:d.switch("home") if d.registered else self.menu())
        self.root.bind("<Return>",lambda e:d.primary())
        d.c.focus_set()
        if new:
            d.info={}
            d.registered=False
            d.used=d.free=d.count=0
            d.drive.set(str(Path.home()/("MemoShuttle Storage "+secrets.token_hex(4))))
            d.switch("setup")
        else:
            d.info=json.loads(protect(path.read_bytes(),False))
            d.registered=True
            d.drive.set(d.info["disk"])
            d.check()
            d.switch("home")
            if not d.running:d.primary()

    def create(self):
        if self.busy or self.active:return
        try:
            records=dict(self.records())
            slot=next((p for p in self.paths if not records.get(p,{}).get("registered")),None)
            if slot is None:return self.say("Уже создано 10 профилей. Войдите в существующий.")
            self.password.set("")
            self.show(slot,True)
        except Exception:self.say("Не удалось прочитать профиль Windows.")

    def primary(self):
        if self.busy or self.active:return
        import unicodedata
        def normalized(s):return unicodedata.normalize("NFC",s.strip()).casefold()
        name=self.name.get().strip()
        pw=self.password.get()
        self.password.set("")
        if not all(1<=len(s)<=32 and s.isprintable() for s in (name,pw)):
            return self.say("Введите логин и пароль от 1 до 32 символов.")
        try:
            matches=[(p,i) for p,i in self.records() if normalized(i["name"])==normalized(name)]
            match=max(matches,key=lambda pair:bool(pair[1].get("registered")),default=None)
        except Exception:return self.say("Не удалось прочитать профиль Windows.")
        if not match:return self.say("Проверьте логин и пароль для этого компьютера.")
        path,info=match
        if path in self.windows and self.windows[path].state=="stopping":
            return self.say("Идёт отключение. Повторите вход через несколько секунд.")
        self.busy=True
        self.say("Проверяем данные…")
        result=queue.Queue()
        def verify():
            try:result.put(unlock(name,pw,info["key"]))
            except Exception:result.put("Нет ответа сервера. Проверьте подключение.")
        def finish():
            if result.empty():return self.root.after(100,finish)
            self.busy=False
            error=result.get()
            if error:return self.say(error)
            try:
                if not info.get("registered"):
                    info["registered"]=True
                    store(path,info)
                self.name.set("");self.password.set("")
                self.show(path)
            except Exception:self.say("Не удалось открыть профиль.")
        threading.Thread(target=verify,daemon=True).start()
        finish()

    def quit(self):
        if any(d.moving or d.pending_folder for d in self.windows.values()):return
        live=[d for d in self.windows.values() if d.running]
        if live and not messagebox.askyesno("MemoShuttle","Закрыть программу и отключить все хранилища?",parent=self.root):return
        for d in live:d.stop.set()
        self.root.destroy()

def main():
    if not WIN:os.umask(0o077)
    if WIN:
        with contextlib.suppress(Exception):ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root=tk.Tk()
    root.withdraw()
    try:
        path=profile_path()
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        lock=open(path.parent/"desktop.lock","a+b")
        try:
            if WIN:
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            messagebox.showinfo("MemoShuttle","Программа уже запущена.")
            return
        Profiles(root,path)
        root.deiconify()
        root.mainloop()
    except Exception as exc:
        messagebox.showerror("MemoShuttle","Не удалось открыть профиль или окно. Ключ удалять не нужно.\n"+type(exc).__name__)

if __name__=="__main__":
    main()
