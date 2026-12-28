from pathlib import Path
src=Path('work/test_accounts.py').read_text().split('    await x.send_json(dict(op="revoke"')[0]
exec(src+'''
    await x.send_json(dict(op="credentials",name="BOB",password="x1"))
    assert "error" in await x.receive_json()
    await login("alice")
    await x.send_json(dict(op="credentials",name="NewUser",password="x1"))
    assert (await x.receive_json())["name"]=="NewUser"
    assert (await api("check",t))["expired"]
    assert "error" in await api("login",name="alice",password="x")
    n=await login("NewUser","x1")
    for reserved in ("alice","NEWuser"):
        z,r=await device(reserved,secrets.token_hex(32))
        assert "error" in r
        await z.close()
    await x.close()
    x=await c.ws_connect('/device')
    await x.send_json(dict(name="Alice",key=key,profile_sync=True))
    assert (await x.receive_json())["name"]=="NewUser"
    X,Y,*_=await asyncio.gather(api("check",n),api("check",u),reply(x,7),reply(y,18))
    assert X["gb"]==7 and Y["gb"]==18
    await x.send_json(dict(op="credentials",name="Alice"))
    assert (await x.receive_json())["name"]=="Alice"
    await login("alice","x1")
    await x.close();await y.close()
    print("taken login, credentials, revoke, reservation, identity recovery, routing and restore OK")
asyncio.run(main())
''')
