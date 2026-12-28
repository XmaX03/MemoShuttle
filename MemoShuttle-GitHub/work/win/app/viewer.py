"""Generate disposable, account-local viewing copies without blocking the socket."""
import os, shutil, sqlite3, subprocess, tempfile, threading, time
from pathlib import Path
from preview import FORMATS, imageio_ffmpeg

class Viewer:
    def __init__(self,folder):
        self.folder=folder
        self.cache=folder/'view'
        self.task=None
        self.failed={}
        self.publish_lock=threading.Lock()
        self.building=None

    def discard(self,uid):
        # A conversion may finish after the original has been removed.
        with self.publish_lock:
            if self.building==uid:
                self.building=None
            self.failed.pop(uid,None)
            for ext in ('.jpg','.mp4'):
                (self.cache/(uid+ext)).unlink(missing_ok=True)

    def handle(self,action,uid,title,size,args):
        ext=title.rpartition('.')[2].lower()
        if ext not in FORMATS:
            return dict(error='Формат не поддерживается')
        video=ext in ('mp4','m4v','mov','webm','mkv','avi')
        self.cache.mkdir(exist_ok=True)
        dst=self.cache/(uid+('.mp4' if video else '.jpg'))
        if action=='view-read':
            pos=args['pos']
            if type(pos)!=int or pos<0 or pos%131072:
                raise ValueError
            with dst.open('rb') as f:
                f.seek(pos)
                return dict(raw=f.read(131072))
        if dst.is_file():
            os.utime(dst,None)
            return dict(size=dst.stat().st_size,kind='video/mp4' if video else 'image/jpeg')
        if self.failed.get(uid,0)>time.monotonic():
            return dict(error='Не удалось подготовить копию')
        if not self.task or not self.task.is_alive():
            self.building=uid
            self.task=threading.Thread(target=self.build,args=(uid,size,ext,video,dst),daemon=True)
            self.task.start()
        return dict(wait=True)

    def build(self,uid,size,ext,video,dst):
        try:
            # Limit the cache to 512 MB. Only generated viewing copies are eligible.
            copies=[p for p in self.cache.iterdir() if len(p.stem)==32 and p.suffix in ('.mp4','.jpg') and all(c in '0123456789abcdef' for c in p.stem)]
            total=sum(p.stat().st_size for p in copies)
            for path in sorted(copies,key=lambda p:p.stat().st_mtime):
                if total<=256*1024**2: break
                if time.time()-path.stat().st_mtime>3600:
                    total-=path.stat().st_size
                    path.unlink()
            if total>256*1024**2 or shutil.disk_usage(self.folder).free<size+64*1024**2:
                raise OSError
            with tempfile.TemporaryDirectory(dir=self.cache,prefix='convert-') as tmp:
                src=Path(tmp)/'input.bin'
                target=Path(tmp)/dst.name
                db=sqlite3.connect(self.folder/'storage.sqlite3')
                try:
                    with src.open('xb') as f:
                        for block, in db.execute('SELECT data FROM blocks WHERE id=? ORDER BY pos',(uid,)):
                            f.write(block)
                finally:
                    db.close()
                if src.stat().st_size!=size: raise OSError
                args=[imageio_ffmpeg.get_ffmpeg_exe(),'-nostdin','-v','error','-threads','2','-max_pixels','64000000',
                      '-protocol_whitelist','file','-f',FORMATS[ext],'-i',str(src),'-map','0:v:0','-map_metadata','-1','-sn']
                if video:
                    args+=['-map','0:a:0?','-vf','scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,fps=24',
                           '-c:v','libx264','-preset','veryfast','-threads','2','-pix_fmt','yuv420p','-crf','25',
                           '-maxrate','440k','-bufsize','880k','-c:a','aac','-b:a','64k','-ac','2','-movflags','+faststart']
                else:
                    args+=['-frames:v','1','-vf',"scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease",'-c:v','mjpeg','-q:v','4','-an']
                args+=['-fs','268435456',str(target)]
                subprocess.run(args,timeout=420,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if not 0<target.stat().st_size<268435456:
                    raise OSError
                with self.publish_lock:
                    if self.building==uid:target.replace(dst)
        except Exception:
            self.failed[uid]=time.monotonic()+60
