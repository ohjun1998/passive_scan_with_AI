"""Observe one ordinary landing-page load on an isolated local app."""
import asyncio, base64, gzip, json, shutil, subprocess, sys, time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from playwright.async_api import async_playwright

APP = {
    "juice": (3000, 24800, "http", "/"), "vulnbank": (5000, 24804, "http", "/"),
    "dvbank": (80, 24807, "http", "/"), "oops": (3000, 24802, "http", "/"),
    "benchmark": (8443, 24801, "https", "/benchmark/"), "vulnerableapp": (9090, 24803, "http", "/VulnerableApp/"),
    "loop": (8080, 24808, "http", "/"),
}
def clean(url):
    s = urlsplit(url)
    return urlunsplit((s.scheme,s.netloc,s.path or "/","",""))
async def main(key):
    port, local, scheme, path = APP[key]
    host = key + ".localhost"
    url = f"{scheme}://{host}:{local}{path}"
    ip = subprocess.check_output(["docker","inspect","-f","{{(index .NetworkSettings.Networks \"passive-lab\").IPAddress}}","site"],text=True).strip()
    async def relay(reader,writer):
        try:
            other, remote = await asyncio.open_connection(ip,port)
        except OSError:
            writer.close()
            return
        async def copy(a,b):
            try:
                while part := await a.read(65536):
                    b.write(part)
                    await b.drain()
            except (OSError, ConnectionError):
                pass
            finally:
                b.close()
        await asyncio.gather(copy(reader,remote),copy(other,writer),return_exceptions=True)
    server = await asyncio.start_server(relay,"127.0.0.1",local)
    async with server:
        for attempt in range(100):
            ready = await asyncio.to_thread(subprocess.run,["curl","--noproxy","*","-ksS","--resolve",f"{host}:{local}:127.0.0.1","--max-time","3","-o","/dev/null","-w","%{http_code}",url],capture_output=True,text=True)
            if ready.stdout.startswith(("2","3")):
                break
            await asyncio.sleep(2)
        else:
            raise RuntimeError(f"landing page did not become ready ({ready.stdout})")
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=shutil.which("google-chrome"),args=["--no-proxy-server",f"--host-resolver-rules=MAP {host} 127.0.0.1"])
            context=await browser.new_context(ignore_https_errors=True,service_workers="block",locale="en-US")
            blocked, failed, events = Counter(),Counter(),[]
            async def restrict(route):
                req=route.request
                parts=urlsplit(req.url)
                if req.method not in ("GET","HEAD") or (parts.hostname,parts.port)!=(host,local):
                    blocked["other origin" if parts.hostname!=host else "other method or port"]+=1
                    await route.abort()
                else:
                    await route.continue_()
            await context.route("**/*",restrict)
            page=await context.new_page()
            def failure(req):
                u=urlsplit(req.url)
                if u.hostname==host and u.port==local:
                    failed[req.resource_type]+=1
            def response(r):
                u=urlsplit(r.url)
                if u.hostname==host and u.port==local:
                    events.append({"url":clean(r.url),"status":r.status,"type":r.request.resource_type})
            page.on("response",response)
            page.on("requestfailed",failure)
            doc=await page.goto(url,wait_until="domcontentloaded",timeout=90000)
            await page.wait_for_timeout(4000)
            if doc is None or not 200<=doc.status<400:
                raise RuntimeError("main document missing")
            title=await page.title()
            headers=await doc.all_headers()
            result={"site":key,"url":url,"final":clean(page.url),"title":title,"status":doc.status,
                    "time":datetime.now(timezone.utc).isoformat(),"observed":events,"blocked":dict(blocked),
                    "failed":dict(failed),"headers":{h:h in headers for h in ("content-security-policy","x-content-type-options","referrer-policy")},
                    "image":subprocess.check_output(["docker","inspect","--format","{{.Image}}","site"],text=True).strip()}
            await browser.close()
    Path("observations").mkdir(exist_ok=True)
    raw=json.dumps(result,ensure_ascii=False,separators=(",",":")).encode()
    Path("observations",key+".json").write_bytes(raw)
    print("SEVEN_EVIDENCE "+key+" "+base64.b64encode(gzip.compress(raw,mtime=0)).decode(),flush=True)
    print("MEASURED", key, result['status'],len(events),title[:120])
asyncio.run(main(sys.argv[1]))
