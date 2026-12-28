import sys,asyncio,secrets
sys.path.insert(0,"outputs/MemoShuttle")
from accounts import Accounts
from aiohttp.test_utils import TestClient,TestServer
from aiohttp import web
async def main():
 a=Accounts(":memory:")
 app=web.Application()
 a.install(app)
 async with TestClient(TestServer(app)) as c:
    async def device(n,k):
        ws=await c.ws_connect('/device')
        await ws.send_json(dict(name=n,key=k,register="x"))
        return ws,await ws.receive_json()
    async def api(action,token="",**kw):
        r=await c.post("/api/"+action,json=kw,headers={"Authorization":"Bearer "+token})
        assert r.status==200,r.status
        return await r.json()
    async def login(n,p="x"):
        return (await api("login",name=n,password=p))["token"]
    key=secrets.token_hex(32)
    x,r=await device("Alice",key)
    assert r["op"]=="connected"
    y,r=await device("Bob",secrets.token_hex(32))
    assert r["op"]=="connected"
    z,r=await device(" ALICE ",secrets.token_hex(32))
    assert "error" in r
    await z.close()
    t,u=await login("alice"),await login("Bob")
    assert (await api("check","bad"))["expired"]
    async def reply(ws,gb):
        m=await ws.receive_json(timeout=4)
        await ws.send_json(dict(op="reply",tag=m["tag"],gb=gb,free=gb))
    X,Y,*_=await asyncio.gather(api("check",t,name="bob"),api("check",u,name="alice"),reply(x,7),reply(y,18))
    assert X["gb"]==7 and Y["gb"]==18
    print("routing and duplicate rejection OK")
    await x.send_json(dict(op="revoke"))
    assert (await x.receive_json())["op"]=="revoke"
    assert (await api("check",t))["expired"]
    t=await login("alice")
    await x.send_json(dict(op="password",password="new"))
    assert (await x.receive_json())["op"]=="password"
    assert (await api("check",t))["expired"]
    t=await login("alice","new")
    assert "error" in await api("login",name="alice",password="x")
    assert "error" in await api("login",name="alice",password="new")
    await x.close()
    await asyncio.sleep(.1)
    assert (await api("check",t))["offline"]
    x,r=await device("Alice",key)
    assert r["op"]=="connected"
    res,_=await asyncio.gather(api("check",u),reply(y,18))
    assert res["gb"]==18
    await api("logout",u)
    assert (await api("check",u))["expired"]
    await x.close();await y.close()
    print("logout, revoke, password, backoff, reconnect OK")
asyncio.run(main())
