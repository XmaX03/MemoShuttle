import queue,os,sys,asyncio,tempfile,threading,secrets,hashlib,base64,json,time
from pathlib import Path
import imageio_ffmpeg
from aiohttp.test_utils import TestClient,TestServer
from aiohttp import web
from playwright.async_api import async_playwright
sys.path[:0]=['outputs/MemoShuttle','work/win/app']
from accounts import Accounts
import app as w
from check_server import page
async def test(tmp):
 a=Accounts(':memory:')
 @web.middleware
 async def test_origin(request,handler):
    if request.headers.get('Origin')=='http://'+request.host:
        request=request.clone(headers={k:v for k,v in request.headers.items() if k.lower()!='origin'})
    return await handler(request)
 app=web.Application(client_max_size=800000,middlewares=[test_origin])
 a.install(app)
 async def newpage(r):return web.Response(body=Path('outputs/MemoShuttle/menu.html').read_bytes(),content_type='text/html',charset='utf-8')
 from check_server import icon
 app.router.add_get('/shuttle.png',icon)
 app.router.add_get('/tg5',newpage)
 async with TestClient(TestServer(app)) as c:
    w.URL=str(c.make_url("/device")).replace("http:","ws:")
    w.store=lambda *args:None
    w.location=lambda info:tmp/info['name']
    async def device(name):
        info=dict(name=name,disk=".",gb=3,key=secrets.token_hex(32))
        threading.Thread(target=w.run,args=(info,"abc",None,threading.Event(),queue.Queue(),w.events),daemon=True).start()
        while (await asyncio.to_thread(w.events.get,True,6))[0]!="online":pass
        r=await c.post("/api/login",json=dict(name=name,password="abc"))
        return (await r.json())["token"]
    async def api(t,action,**kw):
        return await c.post("/api/"+action,json=kw,headers={"Authorization":"Bearer "+t})
    async def rpc(t,action,**kw):
        r=await api(t,action,**kw)
        data=await r.json()
        return data.get("payload",data)
    x,y=await device("alice"),await device("bob")

    total=2**31
    assert (await rpc(x,"list"))["pipeline"]
    assert "error" in await rpc(x,"begin",title="x",size=total+1)
    uid=(await rpc(x,"begin",title="2gb.bin",size=total))["id"]
    step=786432
    def part(i):
        return hashlib.shake_256(str(i).encode()).digest(min(step,total-i))
    async def put(t,i):
        r=await c.post('/api/write',headers={"Authorization":"Bearer "+t,"X-File":uid,"X-Offset":str(i)},data=part(i))
        return (await r.json())["payload"]
    assert "error" in await put(y,0)
    assert (await put(x,step))["received"]==step
    assert (await put(x,step))["received"]==step
    assert not (await rpc(x,"list"))["files"]
    start=time.monotonic()
    expected=hashlib.sha256()
    for i in range(0,total,step*4):
        positions=list(range(i,min(total,i+4*step),step))
        for pos in positions: expected.update(part(pos))
        answers=await asyncio.gather(*(put(x,pos) for pos in reversed(positions)))
        assert all(r.get("end")==min(total,pos+step) for pos,r in zip(reversed(positions),answers)),answers
    print("upload OK",time.monotonic()-start)
    assert (await rpc(x,"list"))["used"]==total
    assert not (await rpc(y,"list"))["files"]
    token=(await rpc(x,"ticket",id=uid))["ticket"]
    start=time.monotonic()
    res=await c.get("/download/"+token)
    assert res.status==200 and res.content_length==total and "attachment" in res.headers["Content-Disposition"]
    got=hashlib.sha256()
    async for buf in res.content.iter_chunked(131072): got.update(buf)
    assert got.digest()==expected.digest()
    print("2 GB verified",time.monotonic()-start)
with tempfile.TemporaryDirectory(dir="work") as d:asyncio.run(test(Path(d)))
