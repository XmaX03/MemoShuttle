set -eu
export PATH="$PWD/work/go/bin:$PATH" GOPATH="$PWD/work/gopath"
cd work/win
python3 - <<'PY'
from pathlib import Path
import zipfile
with zipfile.ZipFile('../launcher/runtime.zip','w',zipfile.ZIP_DEFLATED,compresslevel=3) as z:
 for folder in ['python','app']:
  for f in Path(folder).rglob('*'):
   if f.is_file() and f.suffix not in ('.pdb','.lib','.pyc') and not any(x in f.parts for x in ('include','__pycache__','pip','test','tests')):
    z.write(f)
PY
cd ../launcher
gofmt -w main.go
"$GOPATH/bin/rsrc" -arch amd64 -ico logo.ico -o icon.syso
GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags '-H=windowsgui -s -w' -o ../../outputs/MemoShuttle.exe .
