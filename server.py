from flask import Flask, request, send_file, jsonify
import tempfile, subprocess, os, threading, shutil, uuid, time, json
app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH']=1100*1024*1024
lock=threading.Lock()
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
  duration=num('duration',30,1,600); start=num('start',0,0,36000)
  ratio=request.form.get('ratio','9:16'); a,b=map(int,ratio.split(':'))
  if (a,b) not in [(9,16),(16,9),(1,1),(4,5),(4,3)]: raise ValueError('Tỷ lệ không hợp lệ')
  res=int(num('resolution',720,480,1080)); w=round(res*a/min(a,b)/2)*2; h=round(res*b/min(a,b)/2)*2
  fps=int(num('fps',30,24,30)); br=num('brightness',0,-60,60)/100; co=1+num('contrast',0,-50,80)/100; sat=1+num('sat',0,-100,100)/100
  vf=f'fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase:flags=fast_bilinear,crop={w}:{h},setsar=1'
  if br!=0 or co!=1 or sat!=1: vf+=f',eq=brightness={br}:contrast={co}:saturation={sat}'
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
