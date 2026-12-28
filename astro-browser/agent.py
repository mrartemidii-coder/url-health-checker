"""Private ASTRO browser executor. Receives its scoped key via stdin or environment."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from urllib.parse import urlsplit,unquote
import requests
from playwright.async_api import async_playwright

WIDTH,HEIGHT=1280,720

async def public_url(raw):
    u=urlsplit(raw)
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.port not in (None,80,443):
        raise ValueError('Разрешены публичные HTTP/HTTPS сайты')
    host=u.hostname.rstrip('.').lower()
    if host=='localhost' or host.endswith(('.localhost','.local')):raise ValueError('Локальные адреса закрыты')
    try:
        addresses=await asyncio.get_running_loop().getaddrinfo(host,u.port or (443 if u.scheme=='https' else 80),type=socket.SOCK_STREAM)
    except socket.gaierror:
        # Environments using an outbound HTTP proxy may not expose a local resolver.
        # Resolve through HTTPS only to apply the same public-address checks; do not skip them.
        def resolve_https():
            found=[]
            for kind in ('A','AAAA'):
                r=requests.get('https://cloudflare-dns.com/dns-query',params={'name':host,'type':kind},headers={'Accept':'application/dns-json'},timeout=10)
                r.raise_for_status();body=r.json()
                if body.get('Status') not in (0,3):raise ValueError('Не удалось проверить адрес сайта')
                found.extend(item['data'] for item in body.get('Answer',[]) if item.get('type') in (1,28))
            return found
        found=await asyncio.to_thread(resolve_https)
        addresses=[(None,None,None,None,(ip,0)) for ip in found]
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('Приватные и служебные адреса закрыты')
    return raw

class Browser:
    def __init__(self):self.context=None;self.page=None;self.x=640;self.y=360;self.engine=None
    async def start(self,pw):
        executable=os.environ.get('BROWSER_EXECUTABLE')
        proxy=None
        configured=os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY')
        if configured:
            u=urlsplit(configured)
            proxy={'server':u.scheme+'://'+u.hostname+(':'+str(u.port) if u.port else '')}
            if u.username:proxy['username']=unquote(u.username)
            if u.password:proxy['password']=unquote(u.password)
        self.engine=await pw.chromium.launch(headless=True,executable_path=executable,proxy=proxy,chromium_sandbox=True,ignore_default_args=['--mute-audio'] if os.environ.get('PULSE_SINK')=='astro_browser' else None,args=['--disable-dev-shm-usage','--force-webrtc-ip-handling-policy=disable_non_proxied_udp'])
        await self.reset()
    async def reset(self):
        if self.context:await self.context.close()
        self.context=await self.engine.new_context(viewport={'width':WIDTH,'height':HEIGHT},accept_downloads=False,service_workers='block')
        async def route(r):
            try:
                if r.request.url.startswith(('data:','blob:')):await r.continue_();return
                await public_url(r.request.url)
                if os.environ.get('ASTRO_BROWSER_PROXY_FETCH')=='true':
                    response=await r.fetch(max_redirects=0,timeout=20000)
                    await r.fulfill(response=response)
                else:await r.continue_()
            except Exception:await r.abort('blockedbyclient')
        await self.context.route('**/*',route)
        # WebSocket networking is not needed for control; disallow web-page sockets to internal services.
        async def block_socket(ws):await ws.close()
        await self.context.route_web_socket('**/*',block_socket)
        self.page=await self.context.new_page()
        self.page.set_default_timeout(12000)
        self.page.on('dialog',lambda dialog:dialog.dismiss())
        self.context.on('page',lambda p: asyncio.create_task(p.close()) if p!=self.page else None)
        self.x,self.y=640,360
    async def cursor(self):
        await self.page.evaluate('''([x,y])=>{let e=document.getElementById('__astro_pointer__');if(!e){e=document.createElement('div');e.id='__astro_pointer__';e.style.cssText='position:fixed;z-index:2147483647;width:16px;height:16px;border:3px solid #ff275e;border-radius:50%;pointer-events:none;transform:translate(-50%,-50%);box-shadow:0 0 0 2px white';(document.body||document.documentElement).append(e)}e.style.left=x+'px';e.style.top=y+'px'}''',[self.x,self.y])
    async def record(self,seconds,directory):
        path=directory/'screen.mp4'
        process=await asyncio.create_subprocess_exec('ffmpeg','-hide_banner','-loglevel','error','-y','-f','image2pipe','-vcodec','mjpeg','-framerate','4','-i','pipe:0','-an','-c:v','libx264','-preset','ultrafast','-pix_fmt','yuv420p','-movflags','+faststart','-fs','7900000',str(path),stdin=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        try:
            start=time.monotonic()
            for i in range(seconds*4):
                if i%2==0 and getattr(self,'control_poll',None):
                    for control in await self.control_poll():await self.page.mouse.wheel(0,control['dy'])
                frame=await self.page.screenshot(type='jpeg',quality=60,timeout=5000)
                process.stdin.write(frame);await process.stdin.drain()
                await asyncio.sleep(max(0,start+(i+1)/4-time.monotonic()))
            process.stdin.close();await process.stdin.wait_closed()
            _,error=await asyncio.wait_for(process.communicate(),20)
            if process.returncode or not path.is_file() or path.stat().st_size>8000000:raise ValueError('Запись не сохранилась или слишком большая')
            return path
        finally:
            if process.returncode is None:process.kill();await process.wait()
    async def action(self,a,directory):
        op=a['op']
        if op=='reset':await self.reset()
        elif op=='open':await public_url(a['url']);await self.page.goto(a['url'],wait_until='domcontentloaded',timeout=20000)
        elif op in ('back','forward'):
            await (self.page.go_back if op=='back' else self.page.go_forward)(wait_until='domcontentloaded',timeout=20000)
        elif op=='scroll':await self.page.mouse.wheel(0,a['dy'])
        elif op in ('move','moveRelative'):
            self.x=max(0,min(WIDTH-1,a.get('x',self.x+a.get('dx',0))))
            self.y=max(0,min(HEIGHT-1,a.get('y',self.y+a.get('dy',0))))
            await self.page.mouse.move(self.x,self.y)
        elif op in ('click','clickCurrent'):
            self.x,self.y=a.get('x',self.x),a.get('y',self.y)
            await self.page.mouse.click(self.x,self.y)
        elif op=='type':await self.page.keyboard.insert_text(a['text'])
        elif op=='key':await self.page.keyboard.press(a['key'])
        elif op not in ('shot','record'):raise ValueError('Неизвестное действие')
        await asyncio.sleep(0.3);await self.cursor()
        if op=='record':return await self.record(a['seconds'],directory)
        path=directory/'screen.jpg';await self.page.screenshot(path=str(path),type='jpeg',quality=70,timeout=5000);return path
    async def close(self):
        if self.engine:await self.engine.close()

async def run(config,on_browser=None):
    origin=config['origin'].rstrip('/')
    if not origin.startswith('https://'):raise ValueError('Шлюз должен использовать HTTPS')
    base=origin+'/browser-agent/'+config['serverId']+'/'
    session=requests.Session();session.headers.update({'Authorization':'Bearer '+config['agentKey'],'X-Browser-Temporary':'true' if config.get('temporary',False) else 'false'})
    async with async_playwright() as pw:
        browser=Browser();await browser.start(pw)
        print('Browser executor started',flush=True)
        if on_browser:on_browser(browser)
        async def controls():
            try:
                r=await asyncio.to_thread(session.get,base+'controls',timeout=3)
                if r.status_code!=200:return []
                return [x for x in r.json().get('controls',[]) if isinstance(x.get('dy'),int) and abs(x['dy'])<=1500][:10]
            except requests.RequestException:return []
        browser.control_poll=controls
        try:
            while True:
                try:
                    response=await asyncio.to_thread(session.get,base+'next',timeout=15);
                    if response.status_code in (401,404):
                        print('Executor key revoked or project removed; closing browser',flush=True);break
                    response.raise_for_status();body=response.json()
                    browser.control_enabled=bool(body.get('enabled'))
                    if not body.get('enabled'):
                        if browser.page and browser.page.url!='about:blank':await browser.reset()
                    job=body.get('job')
                    if not job:await asyncio.sleep(1.5);continue
                    with tempfile.TemporaryDirectory(prefix='astro-browser-') as tmp:
                        meta={'x':browser.x,'y':browser.y};path=None
                        try:
                            path=await asyncio.wait_for(browser.action(job['action'],Path(tmp)),65)
                            meta={'x':browser.x,'y':browser.y}
                            meta['page']=await browser.page.evaluate('''()=>({title:document.title.slice(0,160),elements:[...document.querySelectorAll('a,button,input,textarea,select,[role="button"]')].filter(e=>e.getAttribute('type')!=='password').map(e=>{const r=e.getBoundingClientRect();return {text:(e.getAttribute('aria-label')||e.getAttribute('placeholder')||e.innerText||e.getAttribute('name')||'').slice(0,90),tag:e.tagName,x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),visible:r.width>0&&r.height>0&&r.x>=0&&r.y>=0&&r.right<=1280&&r.bottom<=720}}).filter(e=>e.visible).slice(0,45)})''')
                        except Exception as error:
                            # Do not echo URLs, page text or typed secrets into Telegram errors/logs.
                            meta={'error':'Не удалось выполнить действие браузера: '+type(error).__name__}
                        headers={'X-Browser-Job':job['id'],'X-Browser-Lease':job['lease']}
                        files={'meta':(None,json.dumps(meta))}
                        if path:files['file']=(path.name,path.read_bytes(),'video/mp4' if path.suffix=='.mp4' else 'image/jpeg')
                        # Results may be retried by the operator; browser actions are never automatically rerun.
                        result=await asyncio.to_thread(session.post,base+'result',headers=headers,files=files,timeout=35)
                        result.raise_for_status();print('Action result delivered: '+job['action']['op'],flush=True)
                except requests.RequestException:
                    print('Gateway unavailable; waiting to reconnect',flush=True);await asyncio.sleep(5)
        finally:await browser.close()

if __name__=='__main__':
    raw=sys.stdin.readline() if not os.environ.get('ASTRO_BROWSER_CONFIG') else os.environ['ASTRO_BROWSER_CONFIG']
    asyncio.run(run(json.loads(raw)))

