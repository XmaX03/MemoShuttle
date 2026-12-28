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

    import sqlite3
    async def put(t,title):
        uid=(await rpc(t,'begin',title=title,size=4))['id']
        r=await c.post('/api/write',headers={"Authorization":"Bearer "+t,"X-File":uid,"X-Offset":"0"},data=b'test')
        assert (await r.json())['payload']['received']==4
        return uid
    photo=await put(x,'photo.HEIC')
    video=await put(x,'clip.MOV')
    other=await put(x,'sample.pdf')
    second=await put(y,'photo.HEIC')
    assert 'error' in await rpc(y,'delete',id=photo)
    assert 'error' in await rpc(x,'delete',id=other)
    pending=(await rpc(x,'begin',title='pending.jpg',size=4))['id']
    assert 'error' in await rpc(x,'delete',id=pending)
    assert (await rpc(x,'cancel',id=pending))['ok']
    assert (await rpc('','delete',id=photo))['expired']
    ticket=(await rpc(x,'ticket',id=photo))['ticket']
    folder=tmp/'alice'
    db=sqlite3.connect(folder/'storage.sqlite3')
    (folder/'view').mkdir(exist_ok=True)
    for uid,ext in [(photo,'.jpg'),(video,'.mp4')]:
        (folder/'view'/(uid+ext)).write_bytes(b'test')
        with db:db.execute('INSERT INTO previews VALUES(?,?)',(uid,b'demo'))
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless=True)
        p=await browser.new_page(viewport=dict(width=390,height=844))
        p.set_default_timeout(5000)
        p.on('pageerror',lambda e: print('ERROR',e))
        await p.goto(str(c.make_url('/tg5')))
        await p.fill('[name=name]','alice')
        await p.fill('[name=password]','abc')
        await p.click('#signin button')
        for index,(tab,uid) in enumerate([('photo',photo),('video',video)]):
            await p.click('[data-tab='+tab+']')
            await p.click('#files button')
            await p.click('#remove')
            await p.click('#keep')
            assert len((await rpc(x,'list'))['files'])==3-index
            await p.click('#remove')
            await p.click('#erase')
            await p.wait_for_selector('#overlay',state='hidden')
            assert await p.inner_text('#files')=='Здесь пока пусто'
            assert await p.inner_text('#used')==str(8-index*4)+' Б'
            for table in ('files','blocks','previews'):
                assert not db.execute('select * from '+table+' where id=?',(uid,)).fetchall()
            assert not list((folder/'view').glob(uid+'*'))
            print(tab,'delete + cancel OK')
        await p.click('[data-tab=other]')
        await p.click('#files button')
        assert not await p.is_visible('#remove')
        await browser.close()
    assert (await c.get('/download/'+ticket)).status==410
    assert (await rpc(y,'list'))['files'][0]['id']==second
    assert 'error' in await rpc(x,'delete',id=photo)
    assert db.execute('PRAGMA integrity_check').fetchone()==('ok',)
    db.close()
    print('isolation, restrictions, cleanup OK')
with tempfile.TemporaryDirectory(dir="work") as d:asyncio.run(test(Path(d)))
