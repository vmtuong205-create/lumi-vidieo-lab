from flask import Flask, request, send_file, jsonify
import tempfile, subprocess, os, threading, shutil, uuid, time, json
app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH']=1100*1024*1024
lock=threading.Lock()
@app.after_request
def cors(response):
 if request.headers.get('Origin')=='https://lumi-video-lab.onrender.com':
  response.headers['Access-Control-Allow-Origin']=request.headers['Origin']
  response.vary.add('Origin')
 return response
@app.get('/')
def home(): return send_file('index.html')
@app.get('/healthz')
def health(): return 'ok'
@app.post('/render')
def render():
 app.logger.warning('Render request received')
 if not lock.acquire(False): return jsonify(error='Máy chủ đang bận, thử lại sau.'),429
 d=tempfile.mkdtemp()
 try:
  f=request.files['source']; src=os.path.join(d,'source'); f.save(src)
  def num(k,default,lo,hi): return max(lo,min(hi,float(request.form.get(k,default))))
  duration=num('duration',30,.05,600); start=num('start',0,0,36000)
  ratio=request.form.get('ratio','9:16'); a,b=map(int,ratio.split(':'))
  if (a,b) not in [(9,16),(16,9),(1,1),(4,5),(4,3)]: raise ValueError('Tỷ lệ không hợp lệ')
  res=int(num('resolution',720,480,1080)); w=round(res*a/min(a,b)/2)*2; h=round(res*b/min(a,b)/2)*2
  fps=int(num('fps',30,24,30)); br=num('brightness',0,-60,60)/100; co=1+num('contrast',0,-50,80)/100; sat=1+num('sat',0,-100,100)/100
  k=num('strength',100,0,100)/100
  br*=k;co=1+(co-1)*k;sat=1+(sat-1)*k
  vf=f'fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase:flags=fast_bilinear,crop={w}:{h},setsar=1'
  fx=request.form.get('effect','none');tr=request.form.get('transition','none')
  dt=min(duration/2,num('trTime',500,100,1500)/1000)
  cuts=[float(i)*duration for i in json.loads(request.form.get('cuts','[]'))[:120] if 0<float(i)<1]
  dist=f'min(T,{duration}-T)'
  for cut in cuts: dist=f'min({dist},abs(T-{cut}))'
  f=f'clip(({dist})/{dt},0,1)'
  if fx=='mirror': vf+=',hflip'
  zoom={'shake':'1.12','pan':'1.12','float':'1.12','slowzoom':'1.06-0.06*cos(t*0.4)','pulse':'1.04+0.035*sin(t*8)','push':'1.12-0.12*exp(-t*0.3)','drift':'1.16','orbit':'1.16'}.get(fx,'1')
  if tr in ('zoom','softzoom','spin'):
   zoom+=f'+0.16*(1-{f.replace("T","t")})'
  if zoom!='1':
   dx={'pan':'.045*sin(t*.7)','shake':'.012*sin(t*23)','orbit':'.035*sin(t*.65)','drift':'.035*sin(t*.65)'}.get(fx,'0')
   dy={'float':'.045*sin(t*.8)','shake':'.009*cos(t*19)','orbit':'.035*cos(t*.55)','drift':'.035*cos(t*.55)'}.get(fx,'0')
   vf+=f",scale='ceil({w}*({zoom})/2)*2':-2:eval=frame,crop={w}:{h}:'(iw-ow)/2-ow*{dx}':'(ih-oh)/2-oh*{dy}'"
  if tr=='spin':vf+=f",rotate='0.25*(1-{f.replace('T','t')})'"
  if fx=='sway':vf+=",rotate='0.025*sin(t*1.4)'"
  if br or co!=1 or sat!=1:vf+=f',eq=brightness={br}:contrast={co}:saturation={sat}'
  warm=num('warm',0,-60,60)*k*.8;tint=num('tint',0,-60,60)*k*.7
  lo=num('shadows',0,-100,100)*k;hi=num('lights',0,-100,100)*k;fade=num('fadeFilm',0,0,60)*k/100
  gain=json.loads(request.form.get('gain','[1,1,1]'))
  if any([warm,tint,lo,hi,fade]) or gain!=[1,1,1]:
   channels=[]
   for j,offset in enumerate([warm+tint/2,-tint,-warm+tint/2]):
    g=1+(max(.65,min(1.5,float(gain[j])))-1)*k
    channels.append(f"{'rgb'[j]}='((val+({offset})+({lo})*(1-val/255)^2+({hi})*(val/255)^2)*{1-fade}+{128*fade})*{g}'")
   vf+=',format=gbrp,lutrgb='+':'.join(channels)+',format=yuv420p'
  sharp=num('sharp',0,0,100)*k/100
  if sharp:vf+=f',unsharp=5:5:{sharp}'
  overlay={'retro':'ff982a@0.22','neon':'bb15ff@0.21','warmglow':'ffb04a@0.13','coolglow':'4a9fff@0.13','dream':'ffe5bd@0.09'}
  if fx in overlay:vf+=',drawbox=color=0x'+overlay[fx]+':t=fill'
  if fx=='grain':vf+=',noise=alls=8:allf=t+u'
  if fx=='scanline':vf+=',drawgrid=w=iw:h=6:t=1:c=black@0.13'
  if fx=='letterbox':vf+=',drawbox=h=ih*0.12:t=fill,drawbox=y=ih*0.88:h=ih*0.12:t=fill'
  if fx=='vignette' or num('background',0,0,80):vf+=',vignette'
  if fx=='flash':vf+=",drawbox=c=white@0.26:t=fill:enable='gt(sin(t*5),0.97)'"
  if tr in ('fade','black','dip','blurfade','softzoom','zoomout'):
   color='white' if tr in ('dip','blurfade') else 'black'
   vf+=f',fade=in:st=0:d={dt}:c={color},fade=out:st={duration-dt}:d={dt}:c={color}'
   for at in cuts:
    span=min(at,duration-at,dt)
    vf+=f",fade=out:st={at-span}:d={span}:c={color}:enable='lt(t,{at})',fade=in:st={at}:d={span}:c={color}:enable='gte(t,{at})'"
  elif tr in ('wipe','vertical','slide'):
   x,y=('0',f'H*{f}') if tr=='vertical' else (f'-W*{f}' if tr=='slide' else f'W*{f}','0')
   vf+=f",format=yuv420p,split[main][bg];[bg]drawbox=c=black:t=fill[solid];[main][solid]overlay=x='{x.lower().replace('w','W')}':y='{y.lower().replace('h','H')}'"
  elif tr in ('iris','diagonal'):
   # Blend against a solid frame with the same pixel format and time base.
   mask={'wipe':f'lt(X,W*{f})','vertical':f'lt(Y,H*{f})','iris':f'lt(hypot(X-W/2,Y-H/2),hypot(W,H)*{f}/2)','diagonal':f'lt(X/W+0.3*Y/H,1.3*{f})','slide':f'gt(X,W*(1-{f}))'}.get(tr,f)
   color='white' if tr in ('dip','blurfade') else 'black'
   vf+=f",format=yuv420p,split[main][bg];[bg]drawbox=c={color}:t=fill[solid];[main][solid]blend=all_expr='B+(A-B)*({mask})'"
  mode=request.form.get('audioMode','original'); args=['ffmpeg','-nostdin','-loglevel','error','-y','-threads','2','-ss',str(start),'-i',src]
  if mode in ('reference','music','mix'):
   other=os.path.join(d,'audio'); request.files['audio'].save(other); args+=['-stream_loop','-1','-i',other]
  out=os.path.join(d,'out.mp4')
  args+=['-map','0:v:0']
  if mode=='silent': args+=['-an']
  elif mode in ('reference','music'): args+=['-map','1:a:0']
  elif mode=='mix':
   probe=subprocess.run(['ffprobe','-v','error','-select_streams','a','-show_entries','stream=index','-of','csv=p=0',src],capture_output=True,text=True,timeout=15)
   if probe.stdout.strip(): args+=['-filter_complex','[0:a][1:a]amix=inputs=2:duration=first[a]','-map','[a]']
   else: args+=['-map','1:a:0']
  else: args+=['-map','0:a:0?']
  volume=num('volume',100,0,100)/100
  if mode!='silent' and volume!=1:
   if '[a]' in args:
    idx=args.index('-filter_complex')+1
    args[idx]=args[idx].replace('[a]',f',volume={volume}[a]')
   else:args+=['-af',f'volume={volume}']
  args+=['-vf',vf,'-t',str(duration),'-r',str(fps),'-c:v','libx264','-preset','ultrafast','-threads','2','-crf','25','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-movflags','+faststart','-shortest',out]
  args[1:1]=['-filter_threads','1','-filter_complex_threads','1']
  p=subprocess.run(args,capture_output=True,timeout=540)
  app.logger.warning('FFmpeg finished: %s',p.returncode)
  if p.returncode:
   app.logger.error('FFmpeg: %s',p.stderr.decode(errors='replace')[-1800:])
   raise ValueError('FFmpeg: '+p.stderr.decode(errors='replace')[-450:])
  response=send_file(out,mimetype='video/mp4',as_attachment=True,download_name='Lumi-video.mp4')
  response.direct_passthrough=False
  response.call_on_close(lambda: shutil.rmtree(d,ignore_errors=True))
  return response
 except Exception as e:
  shutil.rmtree(d,ignore_errors=True); return jsonify(error=str(e)),400
 finally: lock.release()

@app.errorhandler(413)
def too_large(e): return jsonify(error='Video và nhạc vượt giới hạn 1 GB.'),413

@app.get('/selftest')
def selftest():
 if not lock.acquire(False): return jsonify(error='busy'),429
 try:
  with tempfile.TemporaryDirectory() as d:
   out=os.path.join(d,'test.mp4')
   p=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=blue:s=320x240:r=24','-f','lavfi','-i','sine=frequency=440','-t','1','-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac',out],capture_output=True,timeout=20)
   if p.returncode: return jsonify(error=p.stderr.decode(errors='replace')),500
   q=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','json',out],capture_output=True,text=True,timeout=10)
   return jsonify(bytes=os.path.getsize(out),streams=json.loads(q.stdout))
 finally: lock.release()
