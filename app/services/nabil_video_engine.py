"""First-party NABIL AI renderer: deterministic HTML canvas -> Chromium -> FFmpeg MP4."""
from __future__ import annotations
import base64, json, math, os, shutil, subprocess, threading, time, uuid
from pathlib import Path
from typing import Any
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
AVATAR = ROOT / "app" / "static" / "nabil-lesson-avatar.png"
WORK_ROOT = Path(os.getenv("NABIL_VIDEO_WORKDIR", "/tmp/nabil-video-studio"))
FPS = int(os.getenv("NABIL_VIDEO_FPS", "30"))
WIDTH, HEIGHT = 1920, 1080
JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()

def allocate_scene_timeline(plan: dict[str, Any], duration: float) -> list[dict[str, Any]]:
    scenes = plan.get("scenes") or []
    if len(scenes) < 2: raise ValueError("A lesson video requires at least two connected teaching beats.")
    weights = [max(1, len(" ".join(str(s.get(k) or "") for k in ("narration","concept","student_prompt")).split())) for s in scenes]
    total, cursor, result = sum(weights), 0.0, []
    for i, (scene, weight) in enumerate(zip(scenes, weights)):
        end = duration if i == len(scenes)-1 else cursor + duration * weight / total
        result.append({**scene, "start": round(cursor,6), "end": round(end,6), "duration": round(end-cursor,6)})
        cursor = end
    return result

def _composition_html(plan: dict[str, Any], scenes: list[dict[str, Any]], duration: float) -> str:
    if not AVATAR.is_file(): raise RuntimeError("OFFICIAL_NABIL_AVATAR_NOT_FOUND")
    payload = json.dumps({"title":plan.get("title","NABIL AI"),"language":plan.get("language","ar-LB"),
                          "scenes":scenes,"duration":duration,"avatar":AVATAR.as_uri()},
                         ensure_ascii=False).replace("</","<\\/")
    return r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<style>
@font-face{font-family:NotoArabic;src:local("Noto Sans Arabic"),local("Noto Naskh Arabic")}
*{box-sizing:border-box}html,body{margin:0;width:1920px;height:1080px;overflow:hidden;background:#07111f}
canvas{display:block;width:1920px;height:1080px}
</style></head><body><canvas id="frame" width="1920" height="1080"></canvas><script>
const D=__DATA__,C=document.getElementById("frame").getContext("2d"),A=new Image();A.src=D.avatar;
function box(x,y,w,h,r,fill,stroke){C.beginPath();C.roundRect(x,y,w,h,r);if(fill){C.fillStyle=fill;C.fill()}if(stroke){C.strokeStyle=stroke;C.lineWidth=3;C.stroke()}}
function wrap(txt,x,y,max,line,maxLines,font){C.font=font;C.textAlign="right";C.textBaseline="top";C.direction=D.language.startsWith("ar")?"rtl":"ltr";let words=String(txt||"").split(/\s+/),lines=[],s="";
for(const w of words){let n=s?s+" "+w:w;if(C.measureText(n).width>max&&s){lines.push(s);s=w}else s=n}if(s)lines.push(s);
lines.slice(0,maxLines).forEach((v,i)=>C.fillText(v,x,y+i*line,max));return Math.min(lines.length,maxLines)*line}
function draw(t){C.clearRect(0,0,1920,1080);let g=C.createLinearGradient(0,0,1920,1080);g.addColorStop(0,"#0b1930");g.addColorStop(1,"#101d2b");C.fillStyle=g;C.fillRect(0,0,1920,1080);
C.fillStyle="#162638";C.fillRect(0,0,1920,120);C.fillStyle="#55c7ff";C.fillRect(0,116,1920,4);
C.fillStyle="#f5fbff";C.font="bold 40px NotoArabic,Arial";C.textAlign="right";C.direction="rtl";C.fillText(D.title,1810,40,1500);
box(640,170,1200,790,28,"#102b32","#477d80");C.fillStyle="#e9fff3";C.font="bold 38px NotoArabic,Arial";C.textAlign="right";C.fillText("لوح الأستاذ",1785,205);
let idx=D.scenes.findIndex(s=>t>=s.start&&t<s.end);idx=Math.max(0,idx<0?D.scenes.length-1:idx);let s=D.scenes[idx],p=Math.max(0,Math.min(1,(t-s.start)/Math.max(.01,s.duration))),y=285;
for(let i=0;i<idx;i++){C.fillStyle="#9fc8c0";C.font="bold 25px NotoArabic,Arial";C.textAlign="right";C.fillText("✓ "+String(D.scenes[i].concept||"").slice(0,80),1770,y,1050);y+=48}
C.fillStyle="#68d6ff";C.font="bold 44px NotoArabic,Arial";C.textAlign="right";C.fillText(String(s.concept||""),1770,y,1050);y+=68;
C.fillStyle="#f2f6f4";let n=String(s.narration||"");y+=wrap(n.slice(0,Math.max(1,Math.ceil(n.length*Math.min(1,p*1.45)))),1770,y,1040,48,6,"31px NotoArabic,Arial");
if(s.board&&s.board.action){y+=22;C.fillStyle="#ffe6a6";C.font="bold 29px NotoArabic,Arial";C.fillText("على اللوح",1770,y);y+=45;C.fillStyle="#fff7dd";y+=wrap(s.board.action,1770,y,1040,42,3,"27px NotoArabic,Arial")}
if(s.board&&s.board.example){y+=18;C.fillStyle="#a9e6ff";C.font="bold 28px NotoArabic,Arial";C.fillText("مثال",1770,y);y+=42;C.fillStyle="#e8f5ff";wrap(s.board.example,1770,y,1040,40,3,"27px NotoArabic,Arial")}
if(A.complete&&A.naturalWidth){let scale=Math.min(540/A.naturalWidth,720/A.naturalHeight),w=A.naturalWidth*scale,h=A.naturalHeight*scale;C.drawImage(A,55+(540-w)/2,245+(720-h)/2,w,h)}
else{box(55,245,540,720,24,"#17283b","#f4b942");C.fillStyle="#fff";C.font="28px Arial";C.textAlign="center";C.fillText("NABIL AVATAR MISSING",325,600)}
C.fillStyle="#20364b";C.fillRect(0,1038,1920,42);C.fillStyle="#52c7ff";C.fillRect(0,1038,1920*Math.min(1,t/D.duration),8);
C.fillStyle="#d9eaf7";C.font="22px Arial";C.textAlign="left";C.fillText((t/Math.max(1,D.duration)*100).toFixed(1)+"%",40,1050)}
window.renderAt=t=>{draw(Math.max(0,Math.min(D.duration,t)));return true};window.ready=()=>A.complete&&A.naturalWidth>0;window.renderAt(0);
</script></body></html>""".replace("__DATA__",payload)

def _probe_duration(path: Path) -> float:
    p=subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=noprint_wrappers=1:nokey=1",str(path)],check=True,capture_output=True,text=True,timeout=30)
    d=float(p.stdout.strip())
    if not math.isfinite(d) or d<=0: raise ValueError("Narration audio has no measurable duration.")
    return d

def _status(job_id: str, **changes: Any) -> None:
    with LOCK:
        JOBS[job_id].update(changes,updated_at=time.time())
        WORK_ROOT.joinpath(job_id,"job.json").write_text(json.dumps(JOBS[job_id],ensure_ascii=False,default=str),encoding="utf-8")

def _capture(html_path: Path, frames: Path, duration: float) -> None:
    frames.mkdir(parents=True,exist_ok=True); total=math.ceil(duration*FPS)
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        page=browser.new_page(viewport={"width":WIDTH,"height":HEIGHT},device_scale_factor=1)
        page.goto(html_path.as_uri(),wait_until="load");page.wait_for_function("window.ready && window.ready()",timeout=30000)
        cdp=page.context.new_cdp_session(page); use_begin_frame=True
        for i in range(total):
            ts=i/FPS;page.evaluate("(t)=>window.renderAt(t)",ts);target=frames/f"frame-{i:08d}.png"
            if use_begin_frame:
                try:
                    shot=cdp.send("HeadlessExperimental.beginFrame",{"frameTimeTicks":ts,"interval":1/FPS,"noDisplayUpdates":False,"screenshot":{"format":"png"}})
                    target.write_bytes(base64.b64decode(shot["screenshotData"]))
                except Exception:
                    use_begin_frame=False;page.screenshot(path=str(target),type="png",animations="disabled")
            else: page.screenshot(path=str(target),type="png",animations="disabled")
            if i%max(1,FPS*5)==0: _status(next(k for k,v in JOBS.items() if v.get("working_dir")==str(html_path.parent)),progress=round(5+75*i/max(1,total),1))
        browser.close()

def _run(job_id: str) -> None:
    job=JOBS[job_id];work=Path(job["working_dir"])
    try:
        _status(job_id,status="rendering",progress=2,message="Preparing lesson timeline")
        audio=work/job["audio_name"];duration=_probe_duration(audio);scenes=allocate_scene_timeline(job["plan"],duration)
        html_path=work/"index.html";html_path.write_text(_composition_html(job["plan"],scenes,duration),encoding="utf-8")
        _status(job_id,status="capturing",progress=5,duration_seconds=duration)
        _capture(html_path,work/"frames",duration)
        _status(job_id,status="encoding",progress=82,message="Encoding MP4 and mixing narration")
        output=work/"nabil-lesson.mp4"
        subprocess.run(["ffmpeg","-y","-hide_banner","-loglevel","error","-framerate",str(FPS),"-i",str(work/"frames"/"frame-%08d.png"),
          "-i",str(audio),"-map","0:v:0","-map","1:a:0","-c:v","libx264","-preset","veryfast","-crf","20","-pix_fmt","yuv420p","-r",str(FPS),
          "-c:a","aac","-b:a","192k","-shortest","-movflags","+faststart",str(output)],check=True,capture_output=True,text=True,timeout=max(1800,int(duration*8)))
        probe=subprocess.run(["ffprobe","-v","error","-show_entries","stream=codec_type,width,height,r_frame_rate","-show_entries","format=duration,size","-of","json",str(output)],check=True,capture_output=True,text=True,timeout=30)
        meta=json.loads(probe.stdout);streams=meta.get("streams",[])
        if not output.is_file() or output.stat().st_size<10000: raise RuntimeError("MP4_OUTPUT_EMPTY_OR_TOO_SMALL")
        if not any(s.get("codec_type")=="video" for s in streams) or not any(s.get("codec_type")=="audio" for s in streams): raise RuntimeError("MP4_MISSING_VIDEO_OR_AUDIO_STREAM")
        shutil.rmtree(work / "frames", ignore_errors=True)
        _status(job_id,status="completed",progress=100,output_file=str(output),file_size=output.stat().st_size,metadata=meta,
                lip_sync="not_implemented_not_claimed",message="MP4 created; narration stream verified. Lip-sync is not implemented.")
    except Exception as exc: _status(job_id,status="failed",error=f"{type(exc).__name__}: {exc}",progress=0)

def create_render_job(plan: dict[str,Any],audio_bytes:bytes,audio_filename:str)->str:
    if not audio_bytes: raise ValueError("A real narration audio file is required; silent or synthetic placeholder audio is not accepted.")
    if len(audio_bytes)>100*1024*1024: raise ValueError("Narration upload exceeds 100 MB.")
    suffix=Path(audio_filename or "narration.wav").suffix.lower()
    if suffix not in {".wav",".mp3",".m4a",".aac",".ogg",".flac"}: raise ValueError("Unsupported narration format.")
    job_id=uuid.uuid4().hex;work=WORK_ROOT/job_id;work.mkdir(parents=True,exist_ok=False);audio_name="narration"+suffix
    (work/audio_name).write_bytes(audio_bytes)
    with LOCK: JOBS[job_id]={"job_id":job_id,"status":"queued","progress":0,"working_dir":str(work),"audio_name":audio_name,"plan":plan,"created_at":time.time(),"updated_at":time.time()}
    threading.Thread(target=_run,args=(job_id,),daemon=True,name="nabil-video-"+job_id[:8]).start()
    return job_id

def get_job(job_id:str)->dict[str,Any]|None:
    with LOCK:
        job=JOBS.get(job_id)
        return None if job is None else {k:v for k,v in job.items() if k not in {"plan","working_dir","audio_name","output_file"}}

def get_output_path(job_id:str)->Path|None:
    with LOCK:
        job=JOBS.get(job_id)
        if not job or job.get("status")!="completed": return None
        p=Path(job.get("output_file",""));return p if p.is_file() else None
