from __future__ import annotations
import asyncio, json, os, re, subprocess, time, uuid
from pathlib import Path
from typing import Any
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from media_pipeline import make_voice_map, render_scene_voice, render_comfy_video, verify_video, find_sound_effect, mix_soundtrack
from openrouter_video import build_openrouter_film, list_public_models, estimate_from_api

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DEFAULTS = {
    "ollama_url": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b",
    "comfyui_url": "http://127.0.0.1:8188", "comfyui_workflow": "workflow.sdxl-api.json",
    "comfyui_prompt_node": "6", "comfyui_seed_node": "3", "comfyui_save_node": "",
    "tts_enabled": True, "tts_voice": "ar-LB-LaylaNeural", "output_dir": "outputs",
    "comfyui_video_workflow": "", "comfyui_video_image_node": "", "comfyui_video_prompt_node": "", "comfyui_video_seed_node": "",
    "comfyui_reference_workflow": "", "comfyui_reference_node": "", "comfyui_reference_input": "image",
    "music_file": "", "sfx_dir": "", "music_volume": 0.14, "sfx_volume": 0.55
}
def config():
    data = DEFAULTS.copy()
    if CONFIG_PATH.exists():
        try: data.update(json.loads(CONFIG_PATH.read_text("utf-8")))
        except Exception: pass
    for key in DEFAULTS:
        env = "NABIL_VIDEO_" + key.upper()
        if os.getenv(env) is not None:
            raw = os.environ[env]
            if isinstance(DEFAULTS[key], bool): data[key] = raw.lower() in ("1","true","yes","on")
            else: data[key] = raw
    return data

app = FastAPI(title="NABIL Cartoon Story Engine", version="0.1.0")
JOBS: dict[str, dict[str, Any]] = {}

class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=20, max_length=8000)
    seconds: int = Field(default=45, ge=15, le=180)
    style: str = "cinematic 3D cartoon, warm expressive characters, rich lighting"
    audience: str = "العائلة والأطفال"
    voice: str | None = None
    confirm_cost: bool = False
    max_cost_usd: float | None = Field(default=None, gt=0)

def run(cmd: list[str]):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout)[-2500:])
    return p.stdout

def clean_json(text: str):
    text = re.sub(r"^\s*```(?:json)?|\s*```\s*$", "", text.strip(), flags=re.I)
    return json.loads(text)

async def make_story(prompt: str, seconds: int, audience: str, cfg: dict):
    schema = {"title":"عنوان قصير","logline":"ملخص","characters":[{"name":"اسم","description":"وصف بصري ثابت","voice":"voice role"}],
      "scenes":[{"duration":8,"location":"المكان","action":"الفعل المرئي","camera":"حركة الكاميرا","dialogue":[{"character":"اسم","text":"جملة قصيرة"}],"narration":"تعليق الراوي","visual_prompt":"English detailed image prompt; same character appearance","sound":"ambience and effects"}]}
    instruction = ("أنت مخرج أفلام رسوم متحركة وكاتب سيناريو عربي. حوّل الفكرة إلى قصة مترابطة ببداية ومشكلة وذروة وحل وخاتمة. "
      "اكتب حوارًا عربيًا طبيعيًا موجزًا، واجعل الشخصيات ثابتة الشكل في كل المشاهد. أعد JSON فقط وفق هذا الهيكل: " + json.dumps(schema, ensure_ascii=False) +
      f"\nالمدة المستهدفة {seconds} ثانية. الجمهور: {audience}. الفكرة: {prompt}")
    async with httpx.AsyncClient(timeout=180) as client:
        try:
            r = await client.post(cfg["ollama_url"].rstrip("/") + "/api/generate",
                json={"model":cfg["ollama_model"],"prompt":instruction,"stream":False,"format":"json"})
            r.raise_for_status()
            data = r.json()
            story = clean_json(data.get("response",""))
            if not story.get("scenes"): raise ValueError("Ollama returned no scenes")
            story["_generation"] = "ollama"
            return story
        except Exception as e:
            # Explicitly deterministic fallback; never pretend it was AI-written.
            words = [x.strip() for x in re.split(r"[،؛,.\n]", prompt) if x.strip()]
            subject = words[0] if words else prompt
            return {"title":"حكاية " + subject[:45], "logline":prompt,
              "characters":[{"name":"البطل","description":"friendly expressive stylized 3D cartoon character, consistent costume and face","voice":"narrator"}],
              "_generation":"fallback", "_fallback_reason":str(e)[:300],
              "scenes":[
                {"duration":seconds*.22,"location":"مكان القصة","action":"يظهر البطل ويقدم عالم القصة","camera":"slow cinematic push in","dialogue":[],"narration":"في يوم جميل، بدأت حكايتنا. "+prompt,"visual_prompt":f"{cfg.get('active_style', 'cinematic 3D cartoon, warm expressive characters, rich lighting')}, establishing shot, {prompt}, no text, vertical composition","sound":"soft magical ambience"},
                {"duration":seconds*.28,"location":"المكان نفسه","action":"تظهر المشكلة أو التحدي","camera":"gentle tracking shot","dialogue":[],"narration":"لكن سرعان ما ظهر تحدٍّ يحتاج إلى شجاعة وتفكير.","visual_prompt":f"{cfg.get('active_style', DEFAULTS['style'] if 'style' in DEFAULTS else 'cinematic 3D cartoon')}, emotional story conflict, {prompt}, no text, vertical composition","sound":"subtle suspense"},
                {"duration":seconds*.28,"location":"مكان المواجهة","action":"يحاول البطل إيجاد حل","camera":"dynamic close-up","dialogue":[],"narration":"فكر بطلنا جيدًا، ثم قرر أن يساعد ويبحث عن الحل.","visual_prompt":f"{cfg.get('active_style', 'cinematic 3D cartoon')}, heroic close up, {prompt}, no text, vertical composition","sound":"hopeful orchestral rise"},
                {"duration":seconds*.22,"location":"نهاية سعيدة","action":"تنتهي القصة برسالة إيجابية","camera":"slow pull back","dialogue":[],"narration":"وهكذا انتهت الحكاية، وتعلمنا أن التعاون يصنع الفرق.","visual_prompt":f"{cfg.get('active_style', 'cinematic 3D cartoon')}, joyful cinematic ending, {prompt}, no text, vertical composition","sound":"warm happy resolve"}]}

async def comfy_image(scene: dict, character_bible: str, dest: Path, cfg: dict, seed: int, reference_image: Path | None = None):
    wf_path = cfg.get("comfyui_reference_workflow") if reference_image else cfg.get("comfyui_workflow")
    if not wf_path: return False
    path = Path(wf_path).expanduser()
    if not path.is_absolute(): path = ROOT / path
    if not path.is_file(): return False
    workflow = json.loads(path.read_text("utf-8"))
    pnode, snode = str(cfg.get("comfyui_prompt_node","")), str(cfg.get("comfyui_seed_node",""))
    if not pnode or pnode not in workflow: return False
    workflow[pnode]["inputs"]["text"] = cfg.get("active_style", "cinematic 3D cartoon, warm expressive characters, rich lighting") + ", " + character_bible + ", " + scene["visual_prompt"] + ", no subtitles, no watermark"
    if snode and snode in workflow: workflow[snode]["inputs"]["seed"] = seed
    reference_node = str(cfg.get("comfyui_reference_node") or "")
    if reference_image and (not reference_node or reference_node not in workflow):
        raise RuntimeError("Configured character reference workflow is missing its LoadImage node")
    async with httpx.AsyncClient(timeout=300) as client:
        if reference_image and reference_node and reference_node in workflow:
            with reference_image.open("rb") as handle:
                uploaded = await client.post(
                    cfg["comfyui_url"].rstrip("/") + "/upload/image",
                    data={"type": "input", "overwrite": "true"},
                    files={"image": (reference_image.name, handle, "image/png")},
                )
            uploaded.raise_for_status()
            image_name = uploaded.json().get("name", reference_image.name)
            image_input = str(cfg.get("comfyui_reference_input") or "image")
            workflow[reference_node]["inputs"][image_input] = image_name
        q = (await client.post(cfg["comfyui_url"].rstrip("/")+"/prompt", json={"prompt":workflow})).json()
        pid = q.get("prompt_id")
        if not pid: return False
        for _ in range(240):
            await asyncio.sleep(2)
            hist = (await client.get(cfg["comfyui_url"].rstrip("/")+"/history/"+pid)).json()
            if pid in hist and hist[pid].get("outputs"):
                for node in hist[pid]["outputs"].values():
                    for item in node.get("images",[]):
                        img = await client.get(cfg["comfyui_url"].rstrip("/")+"/view", params=item)
                        if img.status_code == 200:
                            dest.write_bytes(img.content); return True
        return False

def vector_scene(scene: dict, title: str, dest: Path, idx: int):
    # A clean designed fallback frame; image generation is delegated to ComfyUI when configured.
    from PIL import Image, ImageDraw, ImageFont
    W,H=900,1600
    im=Image.new("RGB",(W,H),(13,27,48)); d=ImageDraw.Draw(im)
    for y in range(H):
        c=int(20+45*y/H); d.line((0,y,W,y),fill=(12,c,76+c//2))
    d.ellipse((570,-170,1050,310),fill=(255,190,105))
    d.ellipse((40,250,300,510),fill=(30,112,145))
    d.rounded_rectangle((65,1030,835,1460),radius=42,fill=(245,242,229))
    try:
        font_path="/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        f1=ImageFont.truetype(font_path,54); f2=ImageFont.truetype(font_path,38)
    except Exception: f1=f2=ImageFont.load_default()
    d.text((W//2,1130),title,font=f2,fill=(25,48,70),anchor="mm")
    d.text((W//2,1260),scene.get("action",""),font=f1,fill=(25,48,70),anchor="mm",direction="rtl")
    d.text((W//2,1380),scene.get("narration","")[:100],font=f2,fill=(25,48,70),anchor="mm",direction="rtl")
    im.save(dest,quality=92)

async def tts(text: str, path: Path, voice: str):
    if not text.strip(): return False
    try:
        import edge_tts
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(str(path))
        return path.exists() and path.stat().st_size > 1000
    except Exception:
        return False

def ass_escape(s: str):
    return s.replace("\\","\\\\").replace("{","\\{").replace("}","\\}").replace("\n","\\N")

async def build(job_id: str, req: GenerateRequest):
    if os.getenv("NABIL_VIDEO_PROVIDER", "openrouter").lower() == "openrouter":
        await build_openrouter_film(job_id, req, JOBS, ROOT, config()["output_dir"], float(req.max_cost_usd or 0))
        return
    cfg=config(); cfg["active_style"] = req.style; out=ROOT/cfg["output_dir"]/job_id; out.mkdir(parents=True,exist_ok=True)
    JOBS[job_id].update(status="planning",progress=5)
    story=await make_story(req.prompt,req.seconds,req.audience,cfg)
    (out/"story.json").write_text(json.dumps(story,ensure_ascii=False,indent=2),"utf-8")
    bible="; ".join(f"{c.get('name')}: {c.get('description')}" for c in story.get("characters",[]))
    scenes=story["scenes"]; total=sum(max(1,float(s.get("duration",1))) for s in scenes)
    # Scale scene durations to exact target.
    durations=[max(2,float(s.get("duration",1))*req.seconds/total) for s in scenes]
    total=sum(durations); durations=[x*req.seconds/total for x in durations]
    concat=[]; audio=[]; subtitles=[]; sfx_events=[]; elapsed=0.0
    voice_map=make_voice_map(story.get("characters",[]))
    narrator_voice=req.voice or cfg.get("tts_voice","ar-LB-LaylaNeural")
    render_warnings=[]
    if story.get("_generation") != "ollama":
        render_warnings.append("Ollama story director unavailable; deterministic fallback story used")
    character_reference=None
    if cfg.get("comfyui_reference_workflow") and story.get("characters"):
        reference_prompt="character design reference sheet, full body, neutral light background, distinct readable silhouettes, " + bible + ", consistent cinematic 3D cartoon style, no text"
        reference_scene={"visual_prompt":reference_prompt}
        candidate=out/"character_reference.png"
        try:
            if await comfy_image(reference_scene,bible,candidate,cfg,20261226):
                character_reference=candidate
            else:
                render_warnings.append("Character reference sheet could not be generated")
        except Exception as exc:
            render_warnings.append("Character reference generation failed: "+str(exc)[:180])
    for i,scene in enumerate(scenes):
        JOBS[job_id].update(status="creating scenes",progress=10+int(55*(i+1)/len(scenes)))
        img=out/f"scene_{i:02d}.png"
        try:
            ok=await comfy_image(scene,bible,img,cfg,20261226+i,character_reference)
        except Exception as exc:
            ok=False
            render_warnings.append("ComfyUI image generation failed for scene "+str(i+1)+": "+str(exc)[:180])
        if not ok:
            vector_scene(scene,story.get("title","حكاية"),img,i)
            render_warnings.append("AI image workflow unavailable for scene "+str(i+1)+"; vector fallback used")
        dur=durations[i]
        try:
            generated_video=await render_comfy_video(img,scene,out,i,cfg)
        except Exception as exc:
            generated_video=None
            render_warnings.append("ComfyUI video generation failed for scene "+str(i+1)+": "+str(exc)[:180])
        clip=out/f"clip_{i:02d}.mp4"
        if generated_video:
            run(["ffmpeg","-y","-stream_loop","-1","-i",str(generated_video),"-t",f"{dur:.3f}",
                 "-vf","scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=25,format=yuv420p",
                 "-an","-c:v","libx264","-preset","ultrafast","-pix_fmt","yuv420p",str(clip)])
        else:
            if cfg.get("comfyui_video_workflow"):
                render_warnings.append("ComfyUI video workflow did not return a clip for scene "+str(i+1)+"; camera motion fallback used")
            zoom="min(zoom+0.0007,1.12)"
            vf=f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,zoompan=z='{zoom}':d=1:s=1080x1920:fps=25,format=yuv420p"
            run(["ffmpeg","-y","-loop","1","-i",str(img),"-t",f"{dur:.3f}","-vf",vf,"-r","25","-an","-c:v","libx264","-preset","ultrafast","-pix_fmt","yuv420p",str(clip)])
        concat.append(clip)
        scene_audio,captions=await render_scene_voice(scene,out,i,voice_map,narrator_voice,cfg.get("tts_enabled",True),dur)
        if scene_audio: audio.append(scene_audio)
        effect=find_sound_effect(str(scene.get("sound") or ""),cfg)
        if effect: sfx_events.append((elapsed,effect))
        for start,end,speaker,line in captions:
            clipped_start=min(start,dur)
            clipped_end=min(end,dur)
            if clipped_end>clipped_start:
                subtitles.append((elapsed+clipped_start,elapsed+clipped_end,speaker+": "+line))
        elapsed += dur
    JOBS[job_id]["render_warnings"]=render_warnings
    if cfg.get("tts_enabled",True) and not subtitles:
        raise RuntimeError("No speech could be synthesized; refusing to label a silent film as complete")
    JOBS[job_id].update(status="assembling film",progress=75)
    listfile=out/"concat.txt"
    listfile.write_text("\n".join("file '"+str(p).replace("'","'\\''")+"'" for p in concat),"utf-8")
    silent=out/"silent.mp4"
    run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(listfile),"-c","copy",str(silent)])
    ass=out/"captions.ass"
    lines=["[Script Info]","ScriptType: v4.00+","PlayResX: 1080","PlayResY: 1920","[V4+ Styles]","Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding","Style: Default,DejaVu Sans,48,&H00FFFFFF,&H0000FFFF,&H00102030,&H99000000,1,0,1,3,1,2,70,70,180,1","[Events]","Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    def ts(v):
        h=int(v//3600); m=int(v%3600//60); sec=v%60
        return f"{h}:{m:02d}:{sec:05.2f}"
    for a,b,t in subtitles: lines.append(f"Dialogue: 0,{ts(a)},{ts(b)},Default,,0,0,0,,{ass_escape(t)}")
    ass.write_text("\n".join(lines),"utf-8")
    final=out/"nabil-cinematic-story.mp4"
    ass_filter_path=ass.resolve().as_posix().replace(":","\\:")
    cmd=["ffmpeg","-y","-i",str(silent)]
    if audio:
        # Concatenate the scene voice tracks; pad gaps are not needed because each voice is narration-led.
        alist=out/"audio.txt"; alist.write_text("\n".join("file '"+str(p)+"'" for p in audio),"utf-8")
        merged=out/"voice.mp3"; run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(alist),"-c","copy",str(merged)])
        soundtrack=mix_soundtrack(merged,out/"soundtrack.m4a",req.seconds,cfg,sfx_events)
        cmd += ["-i",str(soundtrack),"-vf",f"ass={ass_filter_path}","-map","0:v:0","-map","1:a:0","-af","apad","-t",str(req.seconds),"-c:v","libx264","-preset","medium","-crf","20","-c:a","aac","-b:a","192k",str(final)]
    else:
        cmd += ["-vf",f"ass={ass.as_posix()}","-c:v","libx264","-preset","medium","-crf","20",str(final)]
    run(cmd)
    qa=verify_video(final,req.seconds)
    (out/"quality-report.json").write_text(json.dumps(qa,ensure_ascii=False,indent=2),"utf-8")
    JOBS[job_id].update(status="complete",progress=100,video_url=f"/api/jobs/{job_id}/video",
        title=story.get("title","NABIL Story"),quality=qa,voice_map=voice_map)
@app.get("/", response_class=HTMLResponse)
def home():
    page = ROOT.parent / "studio.html"
    if page.is_file(): return HTMLResponse(page.read_text("utf-8"))
    return HTMLResponse("<h1>NABIL Story Engine</h1><a href=/docs>API docs</a>")
@app.post("/api/estimate")
async def estimate(req: GenerateRequest):
    if os.getenv("NABIL_VIDEO_PROVIDER", "openrouter").lower() != "openrouter":
        raise HTTPException(400, "Cost preflight is only available for the OpenRouter provider")
    try:
        return await estimate_from_api(req.seconds)
    except Exception as exc:
        raise HTTPException(502, f"Could not estimate video generation: {str(exc)[:500]}")

@app.post("/api/generate")
async def generate(req: GenerateRequest):
    if os.getenv("NABIL_VIDEO_PROVIDER", "openrouter").lower() == "openrouter":
        if not req.confirm_cost or req.max_cost_usd is None:
            raise HTTPException(409, "Explicit cost approval and max_cost_usd are required before paid video generation")
        try:
            estimate_data = await estimate_from_api(req.seconds)
        except Exception as exc:
            raise HTTPException(502, f"Could not verify current video pricing: {str(exc)[:500]}")
        if estimate_data["estimated_cost_usd"] > req.max_cost_usd:
            raise HTTPException(409, "Estimated cost exceeds the approved spending ceiling")
    job_id=uuid.uuid4().hex[:12]
    JOBS[job_id]={"status":"queued","progress":0,"prompt":req.prompt,"created":time.time()}
    asyncio.create_task(build_safe(job_id,req))
    return {"job_id":job_id,"status":"queued","status_url":f"/api/jobs/{job_id}"}
async def build_safe(job_id: str, req: GenerateRequest):
    try:
        await build(job_id, req)
    except Exception as exc:
        JOBS[job_id].update(status="failed", progress=100, error=str(exc)[-1200:])

@app.get("/api/provider/openrouter/models")
async def openrouter_models():
    try:
        return {"models": await list_public_models()}
    except Exception as exc:
        raise HTTPException(502, f"Could not retrieve OpenRouter video models: {str(exc)[:500]}")

@app.get("/api/provider/status")
def provider_status():
    configured = bool(os.getenv("NABIL_VIDEO_OPENROUTER_API_KEY", "").strip())
    return {
        "provider": os.getenv("NABIL_VIDEO_PROVIDER", "openrouter"),
        "connected": configured,
        "message": "OpenRouter video key is configured" if configured else "Add a dedicated NABIL_VIDEO_OPENROUTER_API_KEY secret; no student key is used",
    }

@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    if job_id not in JOBS: raise HTTPException(404,"Job not found")
    return JOBS[job_id]
@app.get("/api/jobs/{job_id}/video")
def video(job_id: str):
    job=JOBS.get(job_id)
    if not job or job.get("status")!="complete": raise HTTPException(404,"Video is not ready")
    path=ROOT/config()["output_dir"]/job_id/"nabil-cinematic-story.mp4"
    if not path.is_file(): raise HTTPException(404,"Video file not found")
    return FileResponse(path,media_type="video/mp4",filename="nabil-cinematic-story.mp4")
