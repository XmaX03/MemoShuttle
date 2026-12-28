from pathlib import Path
import contextlib,os,sqlite3,shutil,tempfile
from vault import location

def target(folder):
    folder=Path(folder).resolve()
    if not folder.is_dir() or folder.parent==folder:
        raise ValueError("Выберите отдельную папку на диске.")
    if any(folder.iterdir()):
        raise ValueError("Выберите пустую папку или создайте новую.")
    return folder

def relocate(profile,info,dest,save,progress):
    root=location(info).resolve()
    dest=target(dest)
    if root==dest or root in dest.parents:
        raise ValueError("Новая папка должна быть вне текущего хранилища.")
    src=root/"storage.sqlite3"
    if not src.is_file():raise ValueError("Старая база не найдена. Подключите исходный диск.")
    final=dest/src.name
    changed=dict(info,disk=str(dest),folder=str(dest))
    with tempfile.TemporaryDirectory(dir=dest,prefix=".memoshuttle-") as tmp:
        stage=Path(tmp)/src.name
        with contextlib.closing(sqlite3.connect(src.as_uri()+"?mode=ro",uri=True)) as db:
            required=db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0]
            if shutil.disk_usage(dest).free<required+32*2**20:
                raise ValueError("На новом диске недостаточно места.")
            with contextlib.closing(sqlite3.connect(stage)) as out:
                db.backup(out,pages=512,progress=lambda _,left,total:progress(int((total-left)*100/max(1,total))))
                out.execute("PRAGMA journal_mode=DELETE")
                if out.execute("PRAGMA integrity_check").fetchall()!=[("ok",)] or out.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Копия не прошла проверку. Старая база сохранена.")
                for sql in ("SELECT id,title,size,received FROM files ORDER BY id","SELECT count(*),sum(length(data)) FROM blocks"):
                    if db.execute(sql).fetchall()!=out.execute(sql).fetchall():
                        raise ValueError("База изменилась во время переноса. Повторите.")
        if any(f!=Path(tmp) for f in dest.iterdir()):
            raise ValueError("Новая папка уже не пуста. Выберите другую.")
        stage.rename(final)
    save(profile,changed)
    return changed
