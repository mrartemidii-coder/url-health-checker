"""Authenticated low-latency browser display; Chromium/CDP is never exposed."""
import asyncio, contextlib, hashlib, hmac, json, os, re, time, tempfile
from pathlib import Path
from aiohttp import web, WSMsgType, ClientSession, FormData
from agent import run, public_url

KEYS={'Enter','Tab','Escape','Backspace','ArrowUp','ArrowDown','ArrowLeft','ArrowRight','Space'}
def valid_ticket(ticket,config,now=None):
    try:
        expires,nonce,signature=ticket.split('.')
        if not re.fullmatch(r'[a-f0-9]{24}',nonce) or not re.fullmatch(r'[a-f0-9]{64}',signature):return False
        remaining=int(expires)-(now if now is not None else time.time())
        if remaining<=0 or remaining>100:return False
        message='stream:'+config['serverId']+':'+expires+':'+nonce
        expected=hmac.new(config['agentKey'].encode(),message.encode(),hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature,expected)
    except (ValueError,AttributeError,TypeError):return False

def parse_command(text):
    if not isinstance(text,str) or len(text)>2100:raise ValueError('Invalid command')
    command,_,value=text.partition(' ')
    if command in ('/click','/move'):
        parts=value.split()
        if len(parts)!=2:raise ValueError('Coordinates required')
        x,y=map(int,parts)
        if not (0<=x<1280 and 0<=y<720):raise ValueError('Coordinates out of bounds')
        return command[1:],(x,y)
    if command=='/scroll':
        dy=int(value)
        if not 0<abs(dy)<=1500:raise ValueError('Scroll out of bounds')
        return 'scroll',dy
    if command=='/record' and value in ('3','5','10','15'):return 'record',int(value)
    if command=='/type' and 0<len(value)<=2000:return 'type',value
    if command=='/key' and value in KEYS:return 'key',value
    if command=='/open' and len(value)<=2000:return 'open',value
    if command in ('/back','/forward','/shot') and not value:return command[1:],None
    raise ValueError('Unsupported command')

class StreamServer:
    def __init__(self,config):
        self.config=config;self.browser=None;self.lock=asyncio.Lock();self.socket=None;self.used={};self.connections=0;self.record_task=None
    async def worker(self):
        while True:
            try:
                await run(self.config,lambda browser:setattr(self,'browser',browser))
                return
            except Exception as error:
                print('Browser start failed: '+type(error).__name__,flush=True)
                await asyncio.sleep(15)
            finally:self.browser=None
    async def health(self,request):return web.json_response({'http':True,'browserReady':self.browser is not None})
    async def wake(self,request):
        if not hmac.compare_digest(request.headers.get('Authorization',''),'Bearer '+self.config['agentKey']):raise web.HTTPNotFound()
        return web.json_response({'accepted':True},status=202)
    async def record(self,seconds,ws):
        try:
            with tempfile.TemporaryDirectory(prefix='astro-clip-') as tmp:
                path=await self.browser.record(seconds,Path(tmp))
                form=FormData();form.add_field('file',path.read_bytes(),filename='screen.mp4',content_type='video/mp4')
                async with ClientSession() as session:
                    async with session.post(self.config['origin']+'/browser-agent/'+self.config['serverId']+'/clip',headers={'Authorization':'Bearer '+self.config['agentKey']},data=form) as response:
                        if response.status!=200:raise ValueError('Delivery failed')
            if not ws.closed:await ws.send_json({'notice':'Видео отправлено в чат бота'})
        except Exception as error:
            if not ws.closed:await ws.send_json({'error':'Не удалось сохранить видео: '+type(error).__name__})
    async def apply(self,command):
        op,value=parse_command(command);b=self.browser
        if b is None or not getattr(b,'control_enabled',False):raise ValueError('Browser is starting or stopped')
        async with self.lock:
            if op=='open':await public_url(value);await b.page.goto(value,wait_until='domcontentloaded',timeout=20000)
            elif op=='click':b.x,b.y=value;await b.page.mouse.click(*value)
            elif op=='move':b.x,b.y=value;await b.page.mouse.move(*value)
            elif op=='scroll':await b.page.mouse.wheel(0,value)
            elif op=='type':await b.page.keyboard.insert_text(value)
            elif op=='key':await b.page.keyboard.press(value)
            elif op in ('back','forward'):await (b.page.go_back if op=='back' else b.page.go_forward)(wait_until='domcontentloaded',timeout=20000)
            await b.cursor()
    async def stream(self,request):
        if request.headers.get('Origin')!=self.config['origin'] or self.connections>=4:raise web.HTTPForbidden()
        self.connections+=1;ws=web.WebSocketResponse(max_msg_size=5000,heartbeat=20);sender=None
        try:
            await ws.prepare(request)
            first=await asyncio.wait_for(ws.receive(),5)
            if first.type!=WSMsgType.TEXT:await ws.close(code=1008);return ws
            try:ticket=json.loads(first.data).get('ticket','')
            except Exception:ticket=''
            self.used={k:v for k,v in self.used.items() if v>time.time()}
            if not valid_ticket(ticket,self.config) or ticket in self.used:await ws.close(code=1008,message=b'Invalid or expired session');return ws
            expires=int(ticket.split('.')[0]);self.used[ticket]=expires
            if self.socket and not self.socket.closed:await self.socket.close(code=1000,message=b'New session')
            self.socket=ws;ack=asyncio.Event();ack.set()
            async def frames():
                while not ws.closed:
                    if time.time()>=expires:await ws.close(code=1000,message=b'Refresh session');return
                    if self.browser is None or not getattr(self.browser,'control_enabled',False):await ws.send_json({'status':'waiting'});await asyncio.sleep(1);continue
                    try:
                        await asyncio.wait_for(ack.wait(),5);ack.clear()
                        async with self.lock:frame=await self.browser.page.screenshot(type='jpeg',quality=45,timeout=5000)
                        await ws.send_bytes(frame)
                    except asyncio.TimeoutError:await ws.close();return
                    except Exception:await asyncio.sleep(.5)
                    await asyncio.sleep(1 if self.record_task and not self.record_task.done() else .3)
            sender=asyncio.create_task(frames())
            async for msg in ws:
                if msg.type!=WSMsgType.TEXT:break
                try:
                    data=json.loads(msg.data)
                    if data.get('ack'):ack.set();continue
                    if time.time()>=expires:break
                    command=data.get('command');op,value=parse_command(command)
                    if op=='record':
                        if self.browser is None or not getattr(self.browser,'control_enabled',False):raise ValueError('Browser not ready')
                        if self.record_task and not self.record_task.done():raise ValueError('Recording already running')
                        self.record_task=asyncio.create_task(self.record(value,ws));await ws.send_json({'notice':'Запись началась · '+str(value)+' секунд'})
                    else:await self.apply(command)
                except Exception as error:await ws.send_json({'error':'Действие не выполнено: '+type(error).__name__})
            return ws
        finally:
            if sender:
                sender.cancel()
                with contextlib.suppress(asyncio.CancelledError):await sender
            self.connections-=1
    async def lifecycle(self,app):
        task=asyncio.create_task(self.worker());yield
        if self.socket:await self.socket.close()
        if self.record_task:self.record_task.cancel()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):await task

def make_app(config):
    if config.get('origin')!='https://astro-host-telegram-gateway.nearbyzinnia16.chatgpt.site':raise ValueError('Unexpected gateway')
    server=StreamServer(config);app=web.Application(client_max_size=5000)
    app.router.add_get('/health',server.health);app.router.add_post('/wake',server.wake);app.router.add_get('/stream',server.stream);app.cleanup_ctx.append(server.lifecycle)
    return app
if __name__=='__main__':
    config=json.loads(os.environ['ASTRO_BROWSER_CONFIG']);config['temporary']=True
    web.run_app(make_app(config),host='0.0.0.0',port=int(os.environ.get('PORT','10000')),access_log=None)
