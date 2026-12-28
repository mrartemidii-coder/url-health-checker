"""Authenticated low-latency browser display; Chromium/CDP is never exposed."""
import asyncio, base64, contextlib, hashlib, hmac, json, os, re, time, tempfile
from pathlib import Path
from aiohttp import web, WSMsgType, ClientSession, ClientTimeout, FormData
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
    if command=='/record':
        if not re.fullmatch(r'[0-9]{1,2}',value) or not 3<=int(value)<=30:raise ValueError('Длительность: целое число от 3 до 30 секунд')
        return 'record',int(value)
    if command=='/type' and 0<len(value)<=2000:return 'type',value
    if command=='/key' and value in KEYS:return 'key',value
    if command=='/open' and len(value)<=2000:return 'open',value
    if command in ('/back','/forward','/shot') and not value:return command[1:],None
    raise ValueError('Unsupported command')

class StreamServer:
    def __init__(self,config):
        self.config=config;self.browser=None;self.lock=asyncio.Lock();self.socket=None;self.used={};self.connections=0;self.record_task=None;self.record_state={'phase':'idle'};self.record_latest=None;self.audio_ready=False;self.audio_daemon=None;self.audio_dir=None
    async def worker(self):
        while True:
            try:
                await run(self.config,lambda browser:setattr(self,'browser',browser))
                return
            except Exception as error:
                print('Browser start failed: '+type(error).__name__,flush=True)
                await asyncio.sleep(15)
            finally:self.browser=None
    async def health(self,request):return web.json_response({'http':True,'browserReady':self.browser is not None,'audioReady':self.audio_ready,'recordingFps':12})
    async def wake(self,request):
        if not hmac.compare_digest(request.headers.get('Authorization',''),'Bearer '+self.config['agentKey']):raise web.HTTPNotFound()
        return web.json_response({'accepted':True},status=202)
    async def record_status(self,phase,seconds,message):
        self.record_state={'phase':phase,'seconds':seconds,'message':message}
        ws=self.socket
        if ws and not ws.closed:
            with contextlib.suppress(Exception):
                await ws.send_json({'recording':self.record_state})

    async def start_audio(self):
        # Dedicated per-process sink, with NO host/device microphone input and
        # no TCP listener. Only audio played by our browser enters the monitor.
        self.audio_dir=tempfile.TemporaryDirectory(prefix='astro-pulse-')
        runtime=self.audio_dir.name;socket_path=runtime+'/native'
        os.environ['XDG_RUNTIME_DIR']=runtime
        os.environ['PULSE_COOKIE']=runtime+'/cookie'
        os.environ['XDG_CONFIG_HOME']=runtime+'/config'
        Path(os.environ['XDG_CONFIG_HOME']).mkdir(mode=0o700,exist_ok=True)
        os.environ['PULSE_SERVER']='unix:'+socket_path
        os.environ['PULSE_SINK']='astro_browser'
        try:
            self.audio_daemon=await asyncio.create_subprocess_exec(
                'pulseaudio','-n','--daemonize=no','--use-pid-file=no','--exit-idle-time=-1',
                '--load=module-native-protocol-unix socket='+socket_path,
                '--load=module-null-sink sink_name=astro_browser rate=48000 channels=2',
                stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            for i in range(20):
                if self.audio_daemon.returncode is not None:break
                check=await asyncio.create_subprocess_exec('pactl','list','short','sources',
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
                out,_=await asyncio.wait_for(check.communicate(),2)
                if check.returncode==0 and b'astro_browser.monitor' in out:
                    self.audio_ready=True;print('Private browser audio sink ready',flush=True);return
                await asyncio.sleep(.25)
        except Exception:pass
        print('Private browser audio sink unavailable',flush=True)
        if self.audio_daemon and self.audio_daemon.returncode is None:
            self.audio_daemon.terminate();await self.audio_daemon.wait()
        os.environ.pop('PULSE_SERVER',None);os.environ.pop('PULSE_SINK',None)

    async def capture_mini(self,browser,seconds,directory):
        """Use actual compositor frames (no repeated Playwright screenshots).
        Capture browser audio concurrently as raw PCM; encode after capture."""
        if not self.audio_ready:raise RuntimeError('audio unavailable')
        fps=12;total=seconds*fps;latest=None;first=asyncio.Event();captured=0
        page=browser.page
        cdp=await browser.context.new_cdp_session(page)
        pending=set()
        async def ack(session_id):
            with contextlib.suppress(Exception):
                await cdp.send('Page.screencastFrameAck',{'sessionId':session_id})
        def receive(event):
            nonlocal latest,captured
            task=asyncio.create_task(ack(event['sessionId']));pending.add(task)
            task.add_done_callback(pending.discard)
            try:
                latest=base64.b64decode(event['data'],validate=True)
                self.record_latest=latest;captured+=1;first.set()
            except Exception:pass
        cdp.on('Page.screencastFrame',receive)
        audio_path=directory/'browser.pcm';audio=None
        try:
            await cdp.send('Page.startScreencast',{'format':'jpeg','quality':55,'maxWidth':854,'maxHeight':480,'everyNthFrame':3})
            await asyncio.wait_for(first.wait(),8)
            with audio_path.open('wb') as raw:
                audio=await asyncio.create_subprocess_exec('parec','--raw','--device=astro_browser.monitor',
                    '--format=s16le','--rate=48000','--channels=2','--latency-msec=80',
                    stdout=raw,stderr=asyncio.subprocess.DEVNULL)
                start=time.monotonic();index=0
                while index<total:
                    if self.browser is not browser or browser.page is not page or not getattr(browser,'control_enabled',False):
                        raise RuntimeError('browser stopped')
                    if audio.returncode is not None:raise RuntimeError('audio capture stopped')
                    await asyncio.sleep(max(0,start+index/fps-time.monotonic()))
                    # Actual frames arrive asynchronously; repeat only the most
                    # recent rendered frame while content is static or late.
                    up_to=min(total,max(index+1,int((time.monotonic()-start)*fps)+1))
                    frame=latest
                    for i in range(index,up_to):
                        (directory/f'frame-{i:03d}.jpg').write_bytes(frame)
                    index=up_to
                await asyncio.sleep(max(0,start+seconds-time.monotonic()))
        finally:
            if audio and audio.returncode is None:
                audio.terminate()
                try:await asyncio.wait_for(audio.wait(),3)
                except asyncio.TimeoutError:audio.kill();await audio.wait()
            with contextlib.suppress(Exception):
                await cdp.send('Page.stopScreencast')
            for task in list(pending):task.cancel()
            with contextlib.suppress(Exception):
                await cdp.detach()
        if not audio_path.is_file() or audio_path.stat().st_size<seconds*48000*4*.70:
            raise RuntimeError('audio capture incomplete')
        print(f'Mini App capture completed: {seconds}s {captured} compositor frames, 12fps target, audio captured',flush=True)
        await self.record_status('encoding',seconds,'Собираю MP4 со звуком…')
        path=directory/'screen.mp4'
        process=await asyncio.create_subprocess_exec(
            'ffmpeg','-hide_banner','-loglevel','error','-y',
            '-threads','1','-framerate',str(fps),'-i',str(directory/'frame-%03d.jpg'),
            '-f','s16le','-ar','48000','-ac','2','-i',str(audio_path),
            '-vf','scale=854:480:force_original_aspect_ratio=decrease:flags=fast_bilinear,pad=854:480:(ow-iw)/2:(oh-ih)/2',
            '-filter_threads','1','-af','apad','-c:a','aac','-b:a','96k',
            '-c:v','libx264','-threads','1','-preset','ultrafast','-crf','28',
            '-maxrate','850k','-bufsize','1700k','-pix_fmt','yuv420p',
            '-movflags','+faststart','-t',str(seconds),str(path),
            stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        try:
            await asyncio.wait_for(process.communicate(),90)
            if process.returncode or not path.is_file() or not 0<path.stat().st_size<=8000000:
                raise RuntimeError('encoding failed')
            return path
        finally:
            if process.returncode is None:
                process.kill();await process.wait()

    async def record(self,seconds):
        phase='recording'
        try:
            browser=self.browser
            await self.record_status('recording',seconds,f'Запись идёт · {seconds} с · со звуком')
            with tempfile.TemporaryDirectory(prefix='astro-clip-') as tmp:
                path=await self.capture_mini(browser,seconds,Path(tmp))
                phase='sending'
                if self.browser is not browser or not getattr(browser,'control_enabled',False):
                    raise RuntimeError('browser stopped')
                await self.record_status('sending',seconds,'Отправляю видео в Telegram…')
                form=FormData();form.add_field('file',path.read_bytes(),filename='screen.mp4',content_type='video/mp4')
                async with ClientSession(timeout=ClientTimeout(total=45)) as session:
                    async with session.post(self.config['origin']+'/browser-agent/'+self.config['serverId']+'/clip',headers={'Authorization':'Bearer '+self.config['agentKey'],'X-Browser-Temporary':'true'},data=form,allow_redirects=False) as response:
                        if response.status!=200:raise RuntimeError('delivery failed')
                        result=await response.json()
                        if result.get('delivered') is not True:raise RuntimeError('delivery not confirmed')
            await self.record_status('done',seconds,'Видео отправлено в чат бота ✓')
        except asyncio.CancelledError:
            self.record_state={'phase':'error','seconds':seconds,'message':'Запись остановлена'}
            raise
        except Exception as error:
            phase=self.record_state.get('phase',phase)
            message={'recording':'Не удалось захватить экран. Повтори после загрузки страницы.','encoding':'Не удалось собрать MP4. Попробуй более короткую запись.','sending':'Видео записано, но Telegram не подтвердил доставку. Попробуй снова.'}.get(phase,'Запись не завершилась. Повтори позже.')
            print('Mini App recording failed: '+phase+' '+type(error).__name__,flush=True)
            await self.record_status('error',seconds,message)
        finally:self.record_latest=None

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
            await ws.send_json({'recording':self.record_state})
            async def frames():
                while not ws.closed:
                    if time.time()>=expires:await ws.close(code=1000,message=b'Refresh session');return
                    if self.browser is None or not getattr(self.browser,'control_enabled',False):await ws.send_json({'status':'waiting'});await asyncio.sleep(1);continue
                    try:
                        await asyncio.wait_for(ack.wait(),5);ack.clear()
                        if self.record_state.get('phase')=='recording':
                            frame=self.record_latest
                            if frame is None:
                                ack.set();await asyncio.sleep(.2);continue
                        else:
                            async with self.lock:frame=await self.browser.page.screenshot(type='jpeg',quality=45,timeout=5000)
                        await ws.send_bytes(frame)
                    except asyncio.TimeoutError:await ws.close();return
                    except Exception:await asyncio.sleep(.5)
                    await asyncio.sleep({'recording':.35,'encoding':.8,'sending':.65}.get(self.record_state.get('phase'),.3))
            sender=asyncio.create_task(frames())
            async for msg in ws:
                if msg.type!=WSMsgType.TEXT:break
                try:
                    data=json.loads(msg.data)
                    if data.get('ack'):ack.set();continue
                    if time.time()>=expires:break
                    command=data.get('command');op,value=parse_command(command)
                    if op=='record':
                        if self.browser is None or not getattr(self.browser,'control_enabled',False):
                            await ws.send_json({'recordError':'Браузер ещё запускается. Дождись первого кадра.'});continue
                        if not self.audio_ready:
                            await ws.send_json({'recordError':'Звук браузера ещё недоступен. Запись не начата.'});continue
                        if self.record_task and not self.record_task.done():
                            await ws.send_json({'recording':self.record_state});continue
                        self.record_task=asyncio.create_task(self.record(value))
                    else:await self.apply(command)
                except ValueError:
                    await ws.send_json({'error':'Действие отклонено. Проверь команду или состояние браузера.'})
                except Exception as error:await ws.send_json({'error':'Действие не выполнено: '+type(error).__name__})
            return ws
        finally:
            if sender:
                sender.cancel()
                with contextlib.suppress(asyncio.CancelledError):await sender
            self.connections-=1
    async def lifecycle(self,app):
        await self.start_audio()
        task=asyncio.create_task(self.worker());yield
        if self.socket:await self.socket.close()
        if self.record_task:
            self.record_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):await self.record_task
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):await task
        if self.audio_daemon and self.audio_daemon.returncode is None:
            self.audio_daemon.terminate();await self.audio_daemon.wait()
        if self.audio_dir:self.audio_dir.cleanup()

def make_app(config):
    if config.get('origin')!='https://astro-host-telegram-gateway.nearbyzinnia16.chatgpt.site':raise ValueError('Unexpected gateway')
    server=StreamServer(config);app=web.Application(client_max_size=5000)
    app.router.add_get('/health',server.health);app.router.add_post('/wake',server.wake);app.router.add_get('/stream',server.stream);app.cleanup_ctx.append(server.lifecycle)
    return app
if __name__=='__main__':
    config=json.loads(os.environ['ASTRO_BROWSER_CONFIG']);config['temporary']=True
    web.run_app(make_app(config),host='0.0.0.0',port=int(os.environ.get('PORT','10000')),access_log=None)

