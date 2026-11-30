import asyncio, subprocess, sys
ports={"juice":(24800,3000),"dvbank":(24807,80),"vulnbank":(24804,5000),"benchmark":(24801,8080),"loop":(24808,8080),"oops":(24802,3000),"vulnerableapp":(24803,9090)}
async def serve(key):
    port, internal=ports[key]
    ip=subprocess.check_output(["docker","inspect","-f",'{{(index .NetworkSettings.Networks "passive-lab").IPAddress}}',"site"],text=True).strip()
    async def relay(r,w):
        try:a,b=await asyncio.open_connection(ip,internal)
        except OSError:w.close();return
        async def copy(src,dst):
            try:
                while data:=await src.read(65536):
                    dst.write(data);await dst.drain()
            except OSError:pass
            finally:dst.close()
        await asyncio.gather(copy(r,b),copy(a,w),return_exceptions=True)
    async with await asyncio.start_server(relay,'127.0.0.1',port) as s:await s.serve_forever()
asyncio.run(serve(sys.argv[1]))
