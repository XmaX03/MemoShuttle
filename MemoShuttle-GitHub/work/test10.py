import os,sys,threading,queue,tempfile,time,asyncio
from pathlib import Path
sys.path[:0]=['work/win/app','outputs/MemoShuttle']
import app as a
from accounts import Accounts
from aiohttp.test_utils import TestServer
from aiohttp import web
import tkinter as tk
ready=threading.Event()
def server():
 global loop
 loop=asyncio.new_event_loop()
 async def serve():
  global server_obj
  api=Accounts(':memory:')
  webapp=web.Application()
  api.install(webapp)
  server_obj=TestServer(webapp)
  await server_obj.start_server()
  a.URL=str(server_obj.make_url('/device')).replace('http:','ws:')
  ready.set()
 loop.run_until_complete(serve())
 loop.run_forever()
threading.Thread(target=server,daemon=True).start()
ready.wait(8)
r=tk.Tk();r.withdraw()
def wait(d,test):
 for i in range(160):
  r.update()
  if test():return
  time.sleep(.05)
 raise ValueError((d.state,d.note))
with tempfile.TemporaryDirectory(dir="work") as tmp:
 path=Path(tmp).resolve()/"device.bin"
 m=a.Profiles(r,path)
 for i in range(10):
    m.create()
    d=m.active
    assert d and not d.registered
    d.name.set("Аккаунт"+str(i));d.password.set("pw"+str(i))
    d.drive.set(str(path.parent/str(i)))
    d.primary()
    wait(d,lambda:d.state=="online")
    assert d.registered and b"pw" not in d.path.read_bytes()
    m.menu()
 assert sum(x.state=="online" for x in m.windows.values())==10
 m.create();assert m.active is None
 try:m.guard(path,path.parent/"1"/"test")
 except ValueError:pass
 else:raise AssertionError
 def login(i,pw):
    m.name.set("аккаунт"+str(i));m.password.set(pw);m.primary()
    wait(d,lambda:not m.busy)
 login(1,"bad");assert m.active is None
 login(0,"pw0");assert m.active.path==path
 m.menu(True)
 wait(d,lambda:not m.windows[path].running)
 assert sum(x.state=="online" for x in m.windows.values())==9
 login(0,"pw0");wait(d,lambda:m.active.state=="online")
 for x in m.windows.values():x.stop.set()
 wait(d,lambda:all(not x.running for x in m.windows.values()))
 print("10 profiles OK")
 r.destroy()
