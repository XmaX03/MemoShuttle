"""Локальное хранилище. Имена с телефона никогда не становятся путями."""
import base64, hashlib, os, re, secrets, shutil, sqlite3, time
from pathlib import Path
from preview import make, FORMATS
from viewer import Viewer

BLOCK=192*1024
MAX=2**31

def location(info):
    if info.get("folder"):return Path(info["folder"])
    root=Path(info["disk"])
    local=Path(os.environ["LOCALAPPDATA"]) if os.name=="nt" else root
    base=local if local.drive.lower()==root.drive.lower() else root
    bucket=hashlib.sha256(info["key"].encode()).hexdigest()[:32]
    return base/"MemoShuttle"/bucket

class Vault:
    def __init__(self,folder,gb):
        folder.mkdir(parents=True,exist_ok=True)
        self.folder=folder
        self.viewer=Viewer(folder)
        self.limit=gb*2**30
        self.db=sqlite3.connect(folder/"storage.sqlite3")
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, title TEXT NOT NULL,
          size INTEGER NOT NULL, received INTEGER NOT NULL, owner TEXT, touched REAL);
        CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY REFERENCES files ON DELETE CASCADE, jpeg BLOB);
        CREATE TABLE IF NOT EXISTS blocks(id TEXT REFERENCES files ON DELETE CASCADE,
          pos INTEGER, data BLOB, PRIMARY KEY(id,pos));
        """)

    def usage(self):
        used,booked,count=self.db.execute("""SELECT coalesce(sum(CASE WHEN owner IS NULL THEN size ELSE 0 END),0),
           coalesce(sum(size),0),count(*) FROM files""").fetchone()
        available=max(0,min(self.limit-booked,shutil.disk_usage(self.folder).free-32*2**20))
        return used,available,count

    def execute(self,action,owner,args):
        try:
            if not isinstance(args,dict) or not owner:
                raise ValueError
            with self.db:
                self.db.execute("DELETE FROM files WHERE owner IS NOT NULL AND touched<?",(time.time()-900,))
                return self._request(action,owner,args)
        except (ValueError,TypeError,KeyError,OverflowError):
            return {"error":"Некорректная часть файла или передача уже завершена."}
        except (sqlite3.Error,OSError):
            return {"error":"Ошибка диска. Проверьте свободное место на компьютере."}

    def _request(self,action,owner,d):
        if action=="list":
            used,free,_=self.usage()
            rows=self.db.execute("SELECT id,title,size FROM files WHERE owner IS NULL ORDER BY rowid DESC")
            return dict(files=[dict(id=i,title=n,size=s) for i,n,s in rows],used=used,free=free,limit=self.limit)
        if action=="begin":
            title,size=d["title"],d["size"]
            if not isinstance(title,str) or not title.isprintable() or not 1<=len(title)<=180 or any(c in title for c in "/\\:") or title.strip() in ("",".",".."):
                return {"error":"Переименуйте файл. Нужны 1–180 символов без разделителей пути."}
            if type(size)!=int or not 0<size<=MAX:
                return {"error":"Выберите непустой файл до 2 ГБ."}
            _,free,count=self.usage()
            if count>=100 or size>free:
                return {"error":"Недостаточно места или достигнут лимит теста в 100 файлов."}
            uid=secrets.token_hex(16)
            self.db.execute("INSERT INTO files VALUES(?,?,?,0,?,?)",(uid,title,size,owner,time.time()))
            return dict(id=uid)
        uid=d["id"]
        if not isinstance(uid,str) or not re.fullmatch("[0-9a-f]{32}",uid):
            raise ValueError
        row=self.db.execute("SELECT size,received,owner FROM files WHERE id=?",(uid,)).fetchone()
        if not row:
            return {"error":"Файл недоступен."}
        size,received,pending=row
        if action=="delete":
            if pending is not None:
                return {"error":"Загрузка ещё не завершена."}
            title=self.db.execute("SELECT title FROM files WHERE id=?",(uid,)).fetchone()[0]
            if title.split(".")[-1].lower() not in FORMATS:
                return {"error":"Можно удалять только фото и видео."}
            self.viewer.discard(uid)
            # SQLite cascades the removal to blocks and previews in this transaction.
            self.db.execute("DELETE FROM files WHERE id=? AND owner IS NULL",(uid,))
            used,free,_=self.usage()
            return dict(deleted=uid,used=used,free=free,limit=self.limit)
        if action=="cancel" and pending==owner:
            self.db.execute("DELETE FROM files WHERE id=? AND owner=?",(uid,owner))
            return {"ok":True}
        if action in ("view-info","view-read") and pending is None:
            title=self.db.execute("SELECT title FROM files WHERE id=?",(uid,)).fetchone()[0]
            return self.viewer.handle(action,uid,title,size,d)
        if action=="thumb" and pending is None:
            cached=self.db.execute("SELECT jpeg FROM previews WHERE id=?",(uid,)).fetchone()
            if cached:
                raw=cached[0]
            else:
                title=self.db.execute("SELECT title FROM files WHERE id=?",(uid,)).fetchone()[0]
                blocks=self.db.execute("SELECT data FROM blocks WHERE id=? ORDER BY pos",(uid,))
                raw=make(self.folder,title,blocks)
                if raw:
                    self.db.execute("INSERT OR REPLACE INTO previews VALUES(?,?)",(uid,raw))
            return dict(jpeg=base64.b64encode(raw).decode() if raw else "")
        pos=d["pos"]
        if type(pos)!=int or not 0<=pos<size or pos%BLOCK:
            raise ValueError
        if action=="read" and pending is None:
            rows=self.db.execute("SELECT data FROM blocks WHERE id=? AND pos>=? ORDER BY pos LIMIT 4",(uid,pos))
            raw=b"".join(row[0] for row in rows)
            return dict(data=base64.b64encode(raw).decode())
        if action=="binary-read" and pending is None:
            rows=self.db.execute("SELECT data FROM blocks WHERE id=? AND pos>=? ORDER BY pos LIMIT 4",(uid,pos))
            return {"raw":b"".join(row[0] for row in rows)}
        if action=="binary-write" and pending==owner:
            raw=d["raw"]
            if not isinstance(raw,bytes) or pos%(4*BLOCK) or len(raw)!=min(4*BLOCK,size-pos):
                raise ValueError
            # A retransmission must match exactly. Every offset is counted once.
            end=pos+len(raw)
            for offset in range(0,len(raw),BLOCK):
                piece=raw[offset:offset+BLOCK]
                inserted=self.db.execute("INSERT OR IGNORE INTO blocks VALUES(?,?,?)",(uid,pos+offset,piece))
                if inserted.rowcount:
                    received+=len(piece)
                else:
                    old=self.db.execute("SELECT data FROM blocks WHERE id=? AND pos=?",(uid,pos+offset)).fetchone()
                    if not old or old[0]!=piece:
                        raise ValueError
            if received>size:
                raise ValueError
            self.db.execute("UPDATE files SET received=?,owner=?,touched=? WHERE id=?",
                            (received,None if received==size else owner,time.time(),uid))
            return dict(received=received,end=end)
        if action in ("put","write") and pending==owner and pos==received:
            raw=base64.b64decode(d["data"],validate=True)
            if len(raw)!=min(BLOCK if action=="put" else BLOCK*4,size-pos):
                raise ValueError
            end=pos+len(raw)
            for offset in range(0,len(raw),BLOCK):
                self.db.execute("INSERT INTO blocks VALUES(?,?,?)",(uid,pos+offset,raw[offset:offset+BLOCK]))
            self.db.execute("UPDATE files SET received=?,owner=?,touched=? WHERE id=?",
                            (end,None if end==size else owner,time.time(),uid))
            return dict(received=end)
        if action=="get" and pending is None:
            block=self.db.execute("SELECT data FROM blocks WHERE id=? AND pos=?",(uid,pos)).fetchone()
            if block:
                return dict(data=base64.b64encode(block[0]).decode("ascii"))
        return {"error":"Файл недоступен."}
