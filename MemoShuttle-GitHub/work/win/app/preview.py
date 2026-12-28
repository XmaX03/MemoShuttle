"""Private JPEG thumbnails, generated only on the storage computer."""
import subprocess, tempfile
from pathlib import Path
import imageio_ffmpeg

FORMATS={'jpg':'mjpeg','jpeg':'mjpeg','png':'png_pipe','webp':'webp_pipe','gif':'gif','heic':'mov','heif':'mov','avif':'mov','mp4':'mov','mov':'mov','m4v':'mov','webm':'matroska','mkv':'matroska','avi':'avi'}

def make(folder,title,blocks):
    ext=title.rpartition('.')[2].lower()
    if ext not in FORMATS:
        return None
    try:
        # A seekable input is needed for some MOV files. No user-controlled path.
        with tempfile.TemporaryDirectory(dir=folder,prefix='preview-') as tmp:
            src=Path(tmp)/'input.bin'
            with src.open('xb') as f:
                for block, in blocks:
                    f.write(block)
            args=[imageio_ffmpeg.get_ffmpeg_exe(),'-nostdin','-v','error','-threads','2',
                  '-max_pixels','64000000','-protocol_whitelist','file','-f',FORMATS[ext],
                  '-i',str(src),'-map','0:v:0','-frames:v','1','-an','-sn',
                  '-vf','scale=240:240:force_original_aspect_ratio=increase,crop=240:240,setsar=1',
                  '-c:v','mjpeg','-q:v','5','-f','image2pipe','pipe:1']
            proc=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                  timeout=7,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if proc.returncode==0 and proc.stdout.startswith(b'\xff\xd8') and len(proc.stdout)<=120000:
                return proc.stdout
    except (OSError,RuntimeError,subprocess.TimeoutExpired):
        pass
    return None
