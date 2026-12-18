from flask import Flask, request, send_file, jsonify
import re, time, tempfile, subprocess, os, threading, shutil, json, math
from werkzeug.exceptions import RequestEntityTooLarge

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1100 * 1024 * 1024
lock = threading.Lock()


@app.after_request
def cors(response):
    if request.headers.get("Origin") == "https://lumi-video-lab.onrender.com":
        response.headers["Access-Control-Allow-Origin"] = request.headers["Origin"]
        response.vary.add("Origin")
    return response


@app.get("/")
def home():
    return send_file("index.html")


@app.get("/healthz")
def health():
    return "ok", 200, {"X-Lumi-Version": "26", "Cache-Control": "no-store"}


@app.get("/ready")
def ready():
    return (
        jsonify(available=not lock.locked(), version=26),
        200,
        {"Cache-Control": "no-store"},
    )


def clip(value, minimum, maximum):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Thông số không hợp lệ.")
    return max(minimum, min(maximum, value))


def probe(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,duration:format=duration",
            "-of",
            "json",
            path,
        ],
        capture_output=True,
        timeout=20,
    )
    if result.returncode:
        raise ValueError("Không đọc được tệp. Hãy kiểm tra video và âm thanh.")
    return json.loads(result.stdout)


def minimum(items):
    if len(items) == 1:
        return items[0]
    mid = len(items) // 2
    return f"min({minimum(items[:mid])},{minimum(items[mid:])})"


jobs = {}
jobs_lock = threading.Lock()


@app.get("/progress/<token>")
def progress(token):
    with jobs_lock:
        job = jobs.get(token)
        if not job:
            return jsonify(phase="waiting"), 200, {"Cache-Control": "no-store"}
        path = job["path"]
        elapsed = time.monotonic() - job["started"]
        duration = job["duration"]
    seconds = 0
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 4096))
            values = re.findall(rb"out_time_us=(\d+)", f.read())
            if values:
                seconds = min(duration, int(values[-1]) / 1e6)
    except FileNotFoundError:
        pass
    return (
        jsonify(
            phase="encoding",
            seconds=round(seconds, 2),
            duration=duration,
            elapsed=round(elapsed, 1),
        ),
        200,
        {"Cache-Control": "no-store"},
    )


@app.post("/cancel/<token>")
def cancel(token):
    with jobs_lock:
        job = jobs.get(token)
        if job:
            job["cancelled"] = True
            if job.get("process"):
                job["process"].terminate()
    return jsonify(cancelled=bool(job))


@app.post("/render")
def render():
    app.logger.warning("Render request received")
    token = None
    acquired = False
    d = None
    try:
        f = request.files["source"]
        acquired = lock.acquire(timeout=12)
        if not acquired:
            return jsonify(error="Máy chủ đang bận, thử lại sau."), 429
        d = tempfile.mkdtemp()
        src = os.path.join(d, "source")
        f.save(src)

        def num(k, default, lo, hi):
            return clip(request.form.get(k, default), lo, hi)

        info = probe(src)
        if not any(st["codec_type"] == "video" for st in info["streams"]):
            raise ValueError("Tệp nguồn không có video.")
        duration = num("duration", 30, 0.05, 600)
        start = num("start", 0, 0, 36000)
        full = num("full", duration, duration, 600)
        raw = json.loads(request.form.get("scenes", "[]"))[:48]
        scenes = []
        for item in raw:
            a = clip(item["start"], 0, 1) * full
            b = clip(item["end"], 0, 1) * full
            if b <= a or a >= duration:
                continue
            scenes.append((a, b, item, f"gte(t,{a:.6f})*lt(t,{b:.6f})"))
        ratio = request.form.get("ratio", "9:16")
        a, b = map(int, ratio.split(":"))
        if (a, b) not in [(9, 16), (16, 9), (1, 1), (4, 5), (4, 3)]:
            raise ValueError("Tỷ lệ không hợp lệ")
        res = int(num("resolution", 720, 480, 1080))
        fast = request.form.get("fast") == "1"
        if fast:
            res = 480
        w = round(res * a / min(a, b) / 2) * 2
        h = round(res * b / min(a, b) / 2) * 2
        fps = int(num("fps", 30, 24, 30))
        if fast:
            fps = 24
        br = num("brightness", 0, -60, 60) / 100
        co = 1 + num("contrast", 0, -50, 80) / 100
        sat = 1 + num("sat", 0, -100, 100) / 100
        k = num("strength", 100, 0, 100) / 100
        br *= k
        co = 1 + (co - 1) * k
        sat = 1 + (sat - 1) * k
        vf = f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase:flags=fast_bilinear,crop={w}:{h},setsar=1"
        if fast:
            # Center-crop before scaling to avoid resampling unused pixels.
            vf = f"fps={fps},crop='min(iw,ih*{w}/{h})':'min(ih,iw*{h}/{w})',scale={w}:{h}:flags=fast_bilinear,setsar=1,format=yuv420p"
        fx = request.form.get("effect", "none")
        tr = request.form.get("transition", "none")
        dt = min(full / 2, num("trTime", 500, 100, 1500) / 1000)
        cuts = [
            clip(i, 0, 1) * full
            for i in json.loads(request.form.get("cuts", "[]"))[:48]
            if 0 < float(i) < 1
        ]
        dist = minimum(["T", f"{full}-T"] + [f"abs(T-{cut})" for cut in cuts])
        f = f"clip(({dist})/{dt},0,1)"
        if fx == "mirror":
            vf += ",hflip"
        zoom = {
            "shake": "1.12",
            "pan": "1.12",
            "float": "1.12",
            "slowzoom": "1.06-0.06*cos(t*0.4)",
            "pulse": "1.04+0.035*sin(t*8)",
            "push": "1.12-0.12*exp(-t*0.3)",
            "drift": "1.16",
            "orbit": "1.16",
        }.get(fx, "1")
        if tr in ("zoom", "softzoom", "spin"):
            zoom += f'+0.16*(1-{f.replace("T","t")})'
        motion = {}
        if fx == "none":
            for a, b, item, gate in scenes:
                key = item.get("fx")
                if key in ("pan", "float", "shake", "slowzoom"):
                    motion.setdefault(key, []).append(gate)

            def active(key):
                return "(" + "+".join(motion.get(key, ["0"])) + ")"

            if motion:
                zoom = (
                    f"1+0.12*({active('pan')}+{active('float')}+{active('shake')})+0.06*(1-cos(t*0.4))*{active('slowzoom')}"
                    + zoom[1:]
                )
        if zoom != "1":
            dx = {
                "pan": ".045*sin(t*.7)",
                "shake": ".012*sin(t*23)",
                "orbit": ".035*sin(t*.65)",
                "drift": ".035*sin(t*.65)",
            }.get(fx, "0")
            dy = {
                "float": ".045*sin(t*.8)",
                "shake": ".009*cos(t*19)",
                "orbit": ".035*cos(t*.55)",
                "drift": ".035*cos(t*.55)",
            }.get(fx, "0")
            if motion:
                dx = f".045*sin(t*.7)*{active('pan')}+.012*sin(t*23)*{active('shake')}"
                dy = (
                    f".045*sin(t*.8)*{active('float')}+.009*cos(t*19)*{active('shake')}"
                )
            vf += f",scale='ceil({w}*({zoom})/2)*2':-2:eval=frame,crop={w}:{h}:'(iw-ow)/2-ow*({dx})':'(ih-oh)/2-oh*({dy})'"
        if tr == "spin":
            vf += f",rotate='0.25*(1-{f.replace('T','t')})'"
        if fx == "sway":
            vf += ",rotate='0.025*sin(t*1.4)'"

        def adjusted(key, base, limit):
            parts = [str(base)]
            for _, _, item, gate in scenes:
                change = clip(item.get(key, 0), -limit, limit) * k / 100
                if change:
                    parts.append(f"({change})*{gate}")
            return "+".join(parts)

        if scenes or br or co != 1 or sat != 1:
            light = adjusted("light", br, 24)
            color = adjusted("color", sat, 55)
            vf += f",eq=brightness='{light}':contrast={co}:saturation='max(0,{color})':eval=frame"
        for _, _, item, gate in scenes:
            tint_shift = clip(item.get("heat", 0), -30, 30) * k / 160
            if fast and tint_shift:
                vf += f",lutyuv=u='val-({tint_shift*78})':v='val+({tint_shift*78})':enable='{gate}'"
            elif tint_shift:
                vf += f",colorbalance=rm={tint_shift}:bm={-tint_shift}:enable='{gate}'"

        warm = num("warm", 0, -60, 60) * k * 0.8
        tint = num("tint", 0, -60, 60) * k * 0.7
        lo = num("shadows", 0, -100, 100) * k
        hi = num("lights", 0, -100, 100) * k
        fade = num("fadeFilm", 0, 0, 60) * k / 100
        gain = json.loads(request.form.get("gain", "[1,1,1]"))
        if fast and gain == [1, 1, 1] and any([warm, tint, lo, hi, fade]):
            vf += f",lutyuv=y='(val+({lo})*(1-val/255)^2+({hi})*(val/255)^2)*{1-fade}+{128*fade}':u='(val-128)*{1-fade}+128+({-.59*warm+.43*tint})':v='(val-128)*{1-fade}+128+({.51*warm+.55*tint})'"
        elif any([warm, tint, lo, hi, fade]) or gain != [1, 1, 1]:
            channels = []
            for j, offset in enumerate([warm + tint / 2, -tint, -warm + tint / 2]):
                g = 1 + (max(0.65, min(1.5, float(gain[j]))) - 1) * k
                channels.append(
                    f"{'rgb'[j]}='((val+({offset})+({lo})*(1-val/255)^2+({hi})*(val/255)^2)*{1-fade}+{128*fade})*{g}'"
                )
            vf += ",format=gbrp,lutrgb=" + ":".join(channels) + ",format=yuv420p"
        sharp = num("sharp", 0, 0, 100) * k / 100
        if sharp:
            vf += f",unsharp=5:5:{sharp}"
        overlay = {
            "retro": "ff982a@0.22",
            "neon": "bb15ff@0.21",
            "warmglow": "ffb04a@0.13",
            "coolglow": "4a9fff@0.13",
            "dream": "ffe5bd@0.09",
        }
        if fx in overlay:
            vf += ",drawbox=color=0x" + overlay[fx] + ":t=fill"
        if fx == "grain":
            vf += ",noise=alls=8:allf=t+u"
        if fx == "scanline":
            vf += ",drawgrid=w=iw:h=6:t=1:c=black@0.13"
        for layer in ("bars", "vignette"):
            gates = [gate for _, _, item, gate in scenes if item.get(layer) is True]
            if not gates:
                continue
            when = "+".join(gates)
            if layer == "bars" and fx != "letterbox":
                vf += f",drawbox=h=ih*0.12:t=fill:enable='{when}',drawbox=y=ih*0.88:h=ih*0.12:t=fill:enable='{when}'"
            if (
                layer == "vignette"
                and fx != "vignette"
                and not num("background", 0, 0, 80)
            ):
                vf += f",vignette=angle=0.675:enable='{when}'"
        if fx == "letterbox":
            vf += ",drawbox=h=ih*0.12:t=fill,drawbox=y=ih*0.88:h=ih*0.12:t=fill"
        if fx == "sparkle":
            for i in range(12):
                vf += f",drawbox=x=iw*{i*.618%1}:y=ih*{i*.381%1}:w=5:h=5:c=0xfff5d2@0.48:t=fill:enable='gt(sin(2*t+{i}),0)'"
        px = num("px", 0.5, 0, 1)
        py = num("py", 0.5, 0, 1)
        radius = num("radius", 45, 10, 100)
        bg = max(num("background", 0, 0, 80), 45 if fx == "vignette" else 0)
        subject = num("subject", 0, 0, 80)
        if bg:
            vf += f",vignette=angle={min(1.3,bg*.015*45/radius)}:x0=w*{px}:y0=h*{py}"
        if subject:
            boost = subject / 220
            vf += f",eq=brightness={boost},vignette=angle={min(1.15,math.sqrt(boost)*1.5*45/radius)}:x0=w*{px}:y0=h*{py}"

        if fx == "flash":
            vf += ",drawbox=c=white@0.26:t=fill:enable='gt(sin(t*5),0.97)'"

        def fade_at(at, kind):
            color = "white" if kind in ("dip", "blurfade") else "black"
            span = min(at, full - at, dt)
            if span < 0.001 or at - span > duration:
                return ""
            return f",fade=out:st={at-span}:d={span}:c={color}:enable='lt(t,{at})',fade=in:st={at}:d={span}:c={color}:enable='gte(t,{at})'"

        if tr == "none":
            for at, _, item, _ in scenes:
                if item.get("tr") in ("dip", "fade"):
                    vf += fade_at(at, item["tr"])
            if request.form.get("edge") == "fade":
                vf += f",fade=in:st=0:d={dt},fade=out:st={full-dt}:d={dt}"
        elif tr in ("fade", "black", "dip", "blurfade", "softzoom"):
            color = "white" if tr in ("dip", "blurfade") else "black"
            vf += (
                f",fade=in:st=0:d={dt}:c={color},fade=out:st={full-dt}:d={dt}:c={color}"
            )
            for at in cuts:
                vf += fade_at(at, tr)
        elif tr in ("slide", "zoomout"):
            progress = f.replace("T", "t")
            scale = (
                ""
                if tr == "slide"
                else f"scale='ceil(iw*(0.65+0.35*{progress})/2)*2':-2:eval=frame,"
            )
            x = f"W*(1-{progress})" if tr == "slide" else "(W-w)/2"
            vf += f",format=yuv420p,split[main][bg];[bg]drawbox=c=black:t=fill[solid];[main]{scale}setsar=1[fg];[solid][fg]overlay=x='{x}':y='(H-h)/2'"
        elif tr in ("wipe", "vertical"):
            x, y = ("0", f"H*{f}") if tr == "vertical" else (f"W*{f}", "0")
            vf += f",format=yuv420p,split[main][bg];[bg]drawbox=c=black:t=fill[solid];[main][solid]overlay=x='{x.lower().replace('w','W')}':y='{y.lower().replace('h','H')}'"
        elif tr in ("iris", "diagonal"):
            # Evaluate the transition on a low-resolution mask.
            # The source remains at output resolution.
            size = 96
            mw = round(size * w / max(w, h) / 2) * 2
            mh = round(size * h / max(w, h) / 2) * 2
            mask = (
                "hypot(X-W/2,Y-H/2)/hypot(W/2,H/2)"
                if tr == "iris"
                else "(X/W+0.3*Y/H)/1.3"
            )
            expr = f"255*lt({mask},{f})"
            vf += f",format=yuv420p,split=3[main][bg][raw];[bg]drawbox=c=black:t=fill[solid];[raw]scale={mw}:{mh}:flags=fast_bilinear,geq=lum='{expr}':cb='{expr}':cr='{expr}',scale={w}:{h}:flags=bilinear,setsar=1[mask];[solid][main][mask]maskedmerge"
        mode = request.form.get("audioMode", "original")
        args = [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-threads",
            "2",
            "-ss",
            str(start),
            "-i",
            src,
        ]
        if mode in ("reference", "music", "mix"):
            other = os.path.join(d, "audio")
            request.files["audio"].save(other)
            if not any(st["codec_type"] == "audio" for st in probe(other)["streams"]):
                raise ValueError(
                    "Tệp nhạc hoặc mẫu không có âm thanh. Chọn âm thanh gốc hoặc tắt tiếng."
                )
            args += ["-stream_loop", "-1", "-i", other]
        out = os.path.join(d, "out.mp4")
        args += ["-map", "0:v:0"]
        volume = num("volume", 100, 0, 100) / 100
        music = num("musicVolume", 100, 0, 100) / 100
        if mode == "silent":
            args += ["-an"]
        elif mode in ("reference", "music"):
            args += ["-map", "1:a:0"]
        elif mode == "mix":
            if any(st["codec_type"] == "audio" for st in info["streams"]):
                args += [
                    "-filter_complex",
                    f"[0:a:0]volume={volume}[src];[1:a:0]volume={music}[music];[src][music]amix=inputs=2:duration=longest[a]",
                    "-map",
                    "[a]",
                ]
            else:
                args += ["-map", "1:a:0"]
        else:
            args += ["-map", "0:a:0?"]
        level = music if mode in ("music", "mix") else volume
        if mode != "silent" and "[a]" not in args and level != 1:
            args += ["-af", f"volume={level}"]
        args += [
            "-vf",
            vf,
            "-t",
            str(duration),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "2",
            "-crf",
            str(
                {4000000: 25, 8000000: 22, 16000000: 19}.get(
                    int(num("quality", 4000000, 4000000, 16000000)), 25
                )
            ),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            out,
        ]
        args[1:1] = ["-filter_threads", "1", "-filter_complex_threads", "1"]
        candidate = request.form.get("job", "")
        if re.fullmatch("[a-f0-9]{32}", candidate):
            token = candidate
            path = os.path.join(d, "progress")
            args[1:1] = ["-progress", path, "-nostats", "-stats_period", "1"]
            job = dict(
                path=path, started=time.monotonic(), duration=duration, cancelled=False
            )
            with jobs_lock:
                jobs[token] = job
        with subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        ) as process:
            if token:
                with jobs_lock:
                    job["process"] = process
                    if job["cancelled"]:
                        process.terminate()
            try:
                _, stderr = process.communicate(timeout=540)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            p = subprocess.CompletedProcess(args, process.returncode, stderr=stderr)
        if token and job["cancelled"]:
            return jsonify(error="Đã dừng xuất."), 409
        app.logger.warning("FFmpeg finished: %s", p.returncode)
        if p.returncode:
            app.logger.error("FFmpeg: %s", p.stderr.decode(errors="replace")[-1800:])
            raise ValueError("FFmpeg: " + p.stderr.decode(errors="replace")[-450:])
        check = probe(out)
        video = next((st for st in check["streams"] if st["codec_type"] == "video"), {})
        if (
            video.get("codec_name") != "h264"
            or not video.get("width")
            or float(video.get("duration", 0)) <= 0
        ):
            raise ValueError("Không xác minh được luồng hình MP4.")
        if (
            mode != "silent"
            and (
                mode != "original"
                or any(st["codec_type"] == "audio" for st in info["streams"])
            )
            and not any(st["codec_name"] == "aac" for st in check["streams"])
        ):
            raise ValueError("Không xác minh được âm thanh AAC.")
        response = send_file(
            out,
            mimetype="video/mp4",
            as_attachment=True,
            download_name="Lumi-video.mp4",
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    except RequestEntityTooLarge:
        raise
    except subprocess.TimeoutExpired:
        return jsonify(error="Quá thời gian. Hãy thử 480p hoặc đoạn ngắn hơn."), 504
    except Exception as e:
        return jsonify(error=str(e)), 400
    finally:
        if token:
            with jobs_lock:
                jobs.pop(token, None)
        # Render runs on Linux. send_file holds an open descriptor until streaming ends.
        if d:
            shutil.rmtree(d, ignore_errors=True)
        if acquired:
            lock.release()


@app.errorhandler(413)
def too_large(e):
    return jsonify(error="Video và nhạc vượt giới hạn 1 GB."), 413


@app.get("/selftest")
def selftest():
    if not lock.acquire(False):
        return jsonify(error="busy"), 429
    try:
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "test.mp4")
            p = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=320x240:r=24",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440",
                    "-t",
                    "1",
                    "-c:v",
                    "libx264",
                    "-threads",
                    "1",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    out,
                ],
                capture_output=True,
                timeout=20,
            )
            if p.returncode:
                return jsonify(error=p.stderr.decode(errors="replace")), 500
            q = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_name",
                    "-of",
                    "json",
                    out,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return jsonify(bytes=os.path.getsize(out), streams=json.loads(q.stdout))
    finally:
        lock.release()
