"""«إنتاج فيديو للدرس»: the lesson the student sees on the board becomes one continuous MP4.

Nothing is rebuilt. The video is made from the lesson that already exists:
  * the lesson's board script (teach.Teacher.script, cached) — its lines, formulas and checked figures (RDKit/plots/geometry);
  * the Gemini voice already saved for each step (lesson_audio). Steps without saved audio are voiced first by the same
    lesson_audio job (Gemini TTS, free share), so a step's voice is never made twice and the video reuses it.
The picture follows the NABIL board: the official NABIL robot, the green chalk board, each item written in while Nabil
explains it, the board scrolling up as the lesson goes on, the current step marked, and the spoken sentence as a caption.
Method of the NABIL video engine (app/services/nabil_video_engine.py): a deterministic HTML page drawn in Chromium,
captured frame by frame, encoded with FFmpeg; the output is checked (video + audio streams, duration, real sound).
Frames are captured only where the picture changes (items appearing, the board scrolling); between changes one frame is
held for as long as needed, so a 10-minute lesson takes minutes, not hours, on a small server.
No lip-sync is claimed: the robot does not move its mouth."""
from __future__ import annotations

import base64
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "static" / "video"
WORK_ROOT = Path(os.getenv("NABIL_VIDEO_WORKDIR", "/tmp/nabil-lesson-video"))
W, H, FPS = 1280, 720, 24
RATE = 24000                     # Gemini TTS: 16-bit mono PCM at 24 kHz
INTRO, GAP, ITEM_IN, SCROLL, OUTRO = 4.0, 0.7, 0.55, 0.6, 5.0
JOBS: Dict[str, Dict[str, Any]] = {}
LOCK = threading.RLock()


class VideoError(RuntimeError):
    pass


# ---------------- formulas: LaTeX drawn to SVG by matplotlib (free, no network) ----------------
def tex_svg(latex: str, color: str = "#fff7d6", size: int = 30) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    t = str(latex or "").strip().strip("$")
    if not t:
        return ""
    if not re.search(r"\\[a-zA-Z]", t):           # chemistry-style formulas: upright letters (R-COOH, not italic)
        t = r"\mathrm{" + t.replace(" ", r"\ ") + "}"
    fig = plt.figure(figsize=(0.01, 0.01))
    try:
        fig.text(0, 0, f"${t}$", fontsize=size, color=color)
        buf = io.StringIO()
        fig.savefig(buf, format="svg", transparent=True, bbox_inches="tight", pad_inches=0.05)
        svg = buf.getvalue()
    except Exception:
        return ""
    finally:
        plt.close(fig)
    return svg[svg.find("<svg"):]


# ---------------- what the video shows, in order ----------------
def plan(script: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One entry per step: its section, its board items (rendered), what Nabil says."""
    out = []
    for si, sec in enumerate(script.get("sections") or []):
        for i, st in enumerate(sec.get("steps") or []):
            items = []
            for it in st.get("board") or []:
                if it.get("k") == "t":
                    items.append({"k": "t", "html": html.escape(str(it.get("text") or "")), "ar": bool(re.search(r"[؀-ۿ]", str(it.get("text"))))})
                elif it.get("k") == "f":
                    svg = tex_svg(it.get("latex", ""))
                    items.append({"k": "f", "html": svg or html.escape(str(it.get("latex") or ""))})
                elif it.get("k") == "fig" and it.get("svg"):
                    items.append({"k": "fig", "html": it["svg"], "cap": html.escape(str(it.get("caption") or ""))})
            out.append({"sec": si, "step": i, "heading": sec.get("heading", "") if i == 0 else "", "items": items, "say": st.get("say", "")})
    return out


def timeline(steps: List[Dict[str, Any]], seconds: List[float]) -> Dict[str, Any]:
    """Start/end of every step and of every item's appearance; narration of step k starts with its first item."""
    t, out = INTRO, []
    for st, dur in zip(steps, seconds):
        n = max(1, len(st["items"]))
        spread = max(dur * 0.6, ITEM_IN * n)            # items are written while Nabil explains, spread over his sentence
        items_at = [round(t + SCROLL + spread * k / n, 3) for k in range(len(st["items"]))]
        length = max(dur, spread + ITEM_IN) + GAP
        out.append({**st, "start": round(t, 3), "voice": round(t + SCROLL * 0.5, 3), "end": round(t + length, 3), "items_at": items_at, "seconds": dur})
        t += length
    return {"steps": out, "duration": round(t + OUTRO, 3)}


def change_times(tl: Dict[str, Any]) -> List[float]:
    """Moments where the picture changes (each lasts a short animation): capture densely there, hold elsewhere."""
    marks = [0.0, INTRO - 0.8]
    for st in tl["steps"]:
        marks += [st["start"]] + st["items_at"]
    marks.append(tl["duration"] - OUTRO)
    return sorted(set(round(m, 3) for m in marks))


def frame_times(tl: Dict[str, Any]) -> List[float]:
    times = set()
    for m in change_times(tl):
        for k in range(int(0.8 * FPS) + 1):           # ~0.8 s of animation after each change, at full frame rate
            times.add(round(m + k / FPS, 4))
    times.add(round(tl["duration"] - 1 / FPS, 4))
    return sorted(x for x in times if 0 <= x < tl["duration"])


def _font_face() -> str:
    def b64(n):
        return base64.b64encode((ASSETS / n).read_bytes()).decode()
    return "".join(
        f"@font-face{{font-family:NabilSans;src:url(data:font/woff2;base64,{b64(f'noto-sans-{s}-{w}-normal.woff2')}) format('woff2');font-weight:{w};unicode-range:{r}}}"
        for s, r in (("arabic-arabic", "U+0600-06FF,U+0750-077F,U+FB50-FDFF,U+FE70-FEFF,U+200C-200E,U+2010-2011"), ("latin", "U+0000-024F,U+2000-206F,U+2070-22FF"))
        for w in (400, 700))


def page_html(script: Dict[str, Any], tl: Dict[str, Any]) -> str:
    robot = base64.b64encode((ASSETS / "nabil-robot.webp").read_bytes()).decode()
    data = json.dumps({"steps": [{k: v for k, v in s.items() if k != "items"} | {"n": len(s["items"])} for s in tl["steps"]],
                       "duration": tl["duration"], "intro": INTRO, "outro": OUTRO, "item_in": ITEM_IN, "scroll": SCROLL},
                      ensure_ascii=False).replace("</", "<\\/")
    blocks = []
    for k, s in enumerate(tl["steps"]):
        head = f'<h3 class="hd" dir="auto" data-k="{k}"><bdi>{s["sec"] + 1}.</bdi> {html.escape(s["heading"])}</h3>' if s["heading"] else ""
        items = "".join(
            f'<div class="it {it["k"]}{" ar" if it.get("ar") else ""}" data-k="{k}" data-i="{i}">{it["html"]}'
            f'{"<div class=cap>" + it["cap"] + "</div>" if it.get("cap") else ""}</div>' for i, it in enumerate(s["items"]))
        blocks.append(f'{head}<div class="st" data-k="{k}">{items}</div>')
    title = html.escape(str(script.get("title") or ""))
    goals = "".join(f"<li>{html.escape(str(g))}</li>" for g in (script.get("goals") or [])[:4])
    summary = "".join(f"<li>{html.escape(str(g))}</li>" for g in (script.get("summary") or [])[:6])
    return f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
{_font_face()}
*{{box-sizing:border-box}}html,body{{margin:0;width:{W}px;height:{H}px;overflow:hidden;background:#07111f;font-family:NabilSans,'Noto Sans Arabic','DejaVu Sans',sans-serif;color:#eef6ff}}
#top{{position:absolute;inset:0 0 auto 0;height:62px;background:#0f1f35;border-bottom:3px solid #55c7ff;display:flex;align-items:center;justify-content:space-between;padding:0 26px}}
#top b{{font-size:24px}}#top .brand{{direction:ltr;font-weight:700;font-size:22px;color:#fff}}#top .brand i{{color:#55c7ff;font-style:normal}}
#robot{{position:absolute;left:18px;bottom:64px;width:300px;height:auto;filter:drop-shadow(0 10px 24px #000a);z-index:3}}
#pointer{{position:absolute;inset:0;width:100%;height:100%;overflow:visible;pointer-events:none;z-index:4}}
#pointer .arm{{fill:none;stroke:#d7e6f4;stroke-width:18;stroke-linecap:round;filter:drop-shadow(0 3px 3px #0009)}}
#pointer .arm-joint{{fill:#55c7ff;stroke:#eaf6ff;stroke-width:4}}
#pointer .stick-shadow{{stroke:#2a1608;stroke-width:12;stroke-linecap:round;opacity:.8}}
#pointer .stick{{stroke:#c58a42;stroke-width:7;stroke-linecap:round;filter:drop-shadow(0 2px 2px #000b)}}
#pointer .tip{{fill:#ffd866;stroke:#fff4c2;stroke-width:3}}
#pointer line,#pointer path{{transition:all .38s cubic-bezier(.2,.75,.25,1)}}
#talk{{position:absolute;left:92px;bottom:40px;width:150px;height:22px;display:flex;gap:6px;justify-content:center;align-items:flex-end}}
#talk span{{width:10px;background:#55c7ff;border-radius:4px;opacity:0;transition:none}}
#board{{position:absolute;right:26px;top:84px;width:880px;height:536px;background:#123b2f;border:10px solid #6b4b2a;border-radius:14px;box-shadow:inset 0 0 60px #0007,0 10px 30px #000a;overflow:hidden}}
#inner{{position:absolute;left:0;right:0;top:0;padding:18px 30px 40px}}
.hd{{text-align:start;margin:16px 0 8px;color:#ffd866;font-size:27px;font-weight:700}}
.st{{border-right:4px solid transparent;padding:4px 12px 4px 4px;margin:4px 0;border-radius:6px}}
.st.now{{border-right-color:#ffd866;background:#ffffff0d}}
.it{{opacity:0;margin:6px 0;color:#f4f7ed;font-size:25px;line-height:1.5;direction:ltr;text-align:left}}.it.ar{{direction:rtl;text-align:right}}
.it.f svg{{height:46px;width:auto}}.it.fig{{text-align:center}}.it.fig svg{{max-width:520px;max-height:220px;width:auto;height:auto}}
.cap{{font-size:18px;color:#cfe8da;direction:ltr}}
#cc{{position:absolute;left:340px;right:26px;bottom:14px;min-height:54px;background:#000b;border-radius:12px;padding:8px 16px;font-size:23px;line-height:1.45;color:#fff;opacity:0}}
#bar{{position:absolute;left:0;bottom:0;height:6px;background:#55c7ff}}
.card{{position:absolute;inset:84px 26px 64px 340px;background:#0f2238ee;border:2px solid #2e4f78;border-radius:18px;padding:28px 36px;opacity:0}}
.card h1{{margin:0 0 14px;font-size:38px;color:#fff}}.card h2{{margin:0 0 8px;font-size:24px;color:#55c7ff}}.card li{{font-size:24px;line-height:1.6;direction:auto}}
</style></head><body>
<div id="top"><b>{title}</b><div class="brand">NABIL <i>AI</i></div></div>
<div id="board"><div id="inner">{''.join(blocks)}</div></div>
<img id="robot" src="data:image/webp;base64,{robot}" alt="">
<svg id="pointer" viewBox="0 0 1280 720" aria-hidden="true">
 <path class="arm" d="M225 510 Q248 522 260 558"/>
 <circle class="arm-joint" cx="260" cy="558" r="10"/>
 <line id="stick-shadow" class="stick-shadow" x1="260" y1="558" x2="260" y2="558"/>
 <line id="stick" class="stick" x1="260" y1="558" x2="260" y2="558"/>
 <circle id="stick-tip" class="tip" cx="260" cy="558" r="7"/>
</svg>
<div id="talk"><span></span><span></span><span></span><span></span><span></span></div>
<div id="cc"></div>
<div class="card" id="intro"><h1>{title}</h1><h2>بنهاية الدرس رح تعرف:</h2><ul>{goals}</ul></div>
<div class="card" id="outro"><h1>الخلاصة</h1><ul>{summary}</ul></div>
<div id="bar"></div>
<script>
const D={data},inner=document.getElementById('inner'),board=document.getElementById('board');
const ease=x=>x<=0?0:x>=1?1:1-Math.pow(1-x,3);
let tops=null;
function layout(){{ // where each step sits once fully written (the board scrolls to keep the current step in view)
  document.querySelectorAll('.it').forEach(e=>e.style.opacity=1);
  tops=D.steps.map((s,k)=>{{const el=document.querySelector('.st[data-k="'+k+'"]');const hd=document.querySelector('.hd[data-k="'+k+'"]');
    const top=(hd||el).offsetTop,bottom=el.offsetTop+el.offsetHeight;return Math.max(0,bottom-board.clientHeight+30, 0)}});
  document.querySelectorAll('.it').forEach(e=>e.style.opacity=0);
}}
function pointToCurrentBoardItem(t,k){{
  const svg=document.getElementById('pointer');
  if(k<0){{svg.style.opacity=0;return}}
  const s=D.steps[k], nodes=[...document.querySelectorAll('.it[data-k="'+k+'"]')];
  if(!nodes.length){{svg.style.opacity=0;return}}
  let idx=0;
  for(let i=0;i<nodes.length;i++)if(t>=s.items_at[i])idx=i;
  const el=nodes[idx], r=el.getBoundingClientRect(), br=board.getBoundingClientRect();
  if(r.width<2||r.height<2){{svg.style.opacity=0;return}}
  // the tip rests where the line starts (right edge for Arabic, left for English/French), like a teacher reading along
  const rtl=getComputedStyle(el).direction==='rtl'||/[\u0600-\u06FF]/.test(el.textContent||'');
  const x=Math.max(br.left+24,Math.min(br.right-24,rtl?r.right-16:r.left+16));
  const y=Math.max(br.top+24,Math.min(br.bottom-24,r.top+r.height*.52));
  const stick=document.getElementById('stick'),shadow=document.getElementById('stick-shadow'),tip=document.getElementById('stick-tip');
  stick.setAttribute('x2',x);stick.setAttribute('y2',y);
  shadow.setAttribute('x2',x);shadow.setAttribute('y2',y);
  tip.setAttribute('cx',x);tip.setAttribute('cy',y);
  svg.style.opacity=1;
}}
window.renderAt=function(t){{
  if(!tops)layout();
  const S=D.steps;let k=-1;for(let i=0;i<S.length;i++)if(t>=S[i].start)k=i;
  // scroll: from the previous step's position to this one's, over D.scroll seconds
  let y=0;if(k>=0){{const from=k>0?tops[k-1]:0,to=tops[k];y=from+(to-from)*ease((t-S[k].start)/D.scroll)}}
  inner.style.transform='translateY('+(-y)+'px)';
  document.querySelectorAll('.st').forEach(e=>e.classList.toggle('now',+e.dataset.k===k));
  document.querySelectorAll('.it').forEach(e=>{{const s=S[+e.dataset.k],a=s.items_at[+e.dataset.i];e.style.opacity=t<a?0:ease((t-a)/D.item_in)}});
  const cc=document.getElementById('cc'),speaking=k>=0&&t>=S[k].voice&&t<S[k].voice+S[k].seconds;
  cc.style.opacity=k>=0&&t<S[k].end?1:0;cc.textContent=k>=0?S[k].say:'';
  document.querySelectorAll('#talk span').forEach((e,i)=>{{e.style.opacity=speaking?1:0;e.style.height=speaking?(8+((i*7+3)%5)*3)+'px':'4px'}});
  const io=document.getElementById('intro'),oo=document.getElementById('outro');
  io.style.opacity=t<D.intro-0.8?1:Math.max(0,1-(t-(D.intro-0.8))/0.6);
  oo.style.opacity=t<D.duration-D.outro?0:ease((t-(D.duration-D.outro))/0.6);
  document.getElementById('bar').style.width=(100*t/D.duration)+'%';
  pointToCurrentBoardItem(t,k);
  return true}};
window.ready=()=>document.fonts.status==='loaded';
window.renderAt(0);
</script></body></html>"""


# ---------------- audio: the saved step voices, laid on one narration track ----------------
def ffmpeg() -> str:
    """The system FFmpeg, or the static one shipped by the imageio-ffmpeg wheel (works on a plain Render service)."""
    exe = None if os.getenv("NABIL_PIP_FFMPEG") == "1" else shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe(path: Path) -> Dict[str, Any]:
    """Streams and duration read by FFmpeg itself (no ffprobe needed)."""
    err = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60).stderr
    d = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", err)
    streams = []
    for m in re.finditer(r"Stream #\S+.*?: (Video|Audio): (\w+)[^\n]*", err):
        st = {"codec_type": m.group(1).lower(), "codec_name": m.group(2)}
        wh = re.search(r", (\d{2,5})x(\d{2,5})", m.group(0))
        if wh:
            st.update(width=int(wh.group(1)), height=int(wh.group(2)))
        streams.append(st)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    return {"duration": dur, "streams": streams}


def _decode(mp3: bytes) -> bytes:
    p = subprocess.run([ffmpeg(), "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"],
                       input=mp3, capture_output=True, check=True, timeout=120)
    return p.stdout


def narration(tl: Dict[str, Any], pcms: List[bytes], out: Path) -> None:
    total = int(tl["duration"] * RATE)
    buf = bytearray(total * 2)
    for st, pcm in zip(tl["steps"], pcms):
        at = int(st["voice"] * RATE) * 2
        buf[at:at + len(pcm)] = pcm[: max(0, len(buf) - at)]
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(buf))


# ---------------- frames and encoding ----------------
def capture(page: Path, times: List[float], frames: Path, progress: Callable[[float], None]) -> None:
    from playwright.sync_api import sync_playwright
    frames.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = _browser(p)
        pg = b.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        pg.goto(page.as_uri(), wait_until="load")
        pg.wait_for_function("window.ready && window.ready()", timeout=30000)
        for i, t in enumerate(times):
            pg.evaluate("t => window.renderAt(t)", t)
            pg.screenshot(path=str(frames / f"f{i:06d}.jpg"), type="jpeg", quality=88)
            if i % 40 == 0:
                progress(i / max(1, len(times)))
        b.close()


def encode(times: List[float], duration: float, frames: Path, audio: Path, out: Path) -> None:
    lst = frames / "list.txt"
    with open(lst, "w") as f:
        for i, t in enumerate(times):
            nxt = times[i + 1] if i + 1 < len(times) else duration
            f.write(f"file 'f{i:06d}.jpg'\nduration {max(1 / FPS, nxt - t):.4f}\n")
        f.write(f"file 'f{len(times) - 1:06d}.jpg'\n")
    subprocess.run([ffmpeg(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(audio),
                    "-map", "0:v:0", "-map", "1:a:0", "-vf", f"fps={FPS},format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "22", "-tune", "stillimage", "-c:a", "aac", "-b:a", "128k", "-t", f"{duration:.3f}",
                    "-movflags", "+faststart", str(out)], check=True, capture_output=True, timeout=3600)


def verify(out: Path, expected: float) -> Dict[str, Any]:
    """The MP4 must exist, carry a video and an audio stream, last as long as the lesson, and the audio must be real sound."""
    if not out.is_file() or out.stat().st_size < 20000:
        raise VideoError("MP4_MISSING_OR_TOO_SMALL")
    meta = probe(out)
    kinds = [x.get("codec_type") for x in meta["streams"]]
    if "video" not in kinds or "audio" not in kinds:
        raise VideoError("MP4_MISSING_VIDEO_OR_AUDIO_STREAM")
    dur = meta["duration"]
    if abs(dur - expected) > 1.5:
        raise VideoError(f"MP4_DURATION_{dur:.1f}_EXPECTED_{expected:.1f}")
    v = subprocess.run([ffmpeg(), "-v", "info", "-i", str(out), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=300).stderr
    mean = float((re.search(r"mean_volume:\s*(-?[\d.]+) dB", v) or [0, "-99"])[1])
    if mean < -45:
        raise VideoError(f"MP4_AUDIO_SILENT_{mean}dB")
    return {"duration": dur, "size": out.stat().st_size, "streams": meta["streams"], "mean_volume_db": mean}


def _browser(p):
    """Chromium for drawing the frames; on a server where it is not installed yet, it is downloaded once (free)."""
    args = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
    try:
        return p.chromium.launch(headless=True, args=args)
    except Exception as exc:
        if "Executable doesn't exist" not in str(exc) and "playwright install" not in str(exc):
            raise
    import sys
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True, capture_output=True, timeout=900)
    return p.chromium.launch(headless=True, args=args)


# ---------------- the job ----------------
def _set(jid: str, **kw) -> None:
    with LOCK:
        JOBS[jid].update(kw, updated=time.time())


def _run(jid: str, script: Dict[str, Any], step_audio: List[bytes]) -> None:
    work = WORK_ROOT / jid
    try:
        _set(jid, status="preparing", progress=3, message="عم حضّر اللوح والصوت…")
        steps = plan(script)
        pcms = [_decode(a) for a in step_audio]
        seconds = [len(p) / 2 / RATE for p in pcms]
        tl = timeline(steps, seconds)
        page = work / "lesson.html"
        page.write_text(page_html(script, tl), encoding="utf-8")
        narration(tl, pcms, work / "narration.wav")
        times = frame_times(tl)
        _set(jid, status="drawing", progress=8, message="عم صوّر اللوح خطوة خطوة…", duration=tl["duration"], frames=len(times))
        capture(page, times, work / "frames", lambda x: _set(jid, progress=round(8 + 72 * x, 1)))
        _set(jid, status="encoding", progress=82, message="عم ركّب الصوت على الصورة (MP4)…")
        out = work / "nabil-lesson.mp4"
        encode(times, tl["duration"], work / "frames", work / "narration.wav", out)
        meta = verify(out, tl["duration"])
        shutil.rmtree(work / "frames", ignore_errors=True)
        _set(jid, status="done", progress=100, message="✅ الفيديو جاهز.", output=str(out), check=meta)
    except Exception as exc:
        _set(jid, status="failed", progress=0, message="ما قدرت إعمل الفيديو: " + f"{type(exc).__name__}: {str(exc)[:200]}")


def busy() -> bool:
    with LOCK:
        return any(j["status"] not in ("done", "failed") for j in JOBS.values())


def reserve(lesson_id: str, lang: str) -> str:
    """One video at a time (it takes the whole small server)."""
    if busy():
        raise VideoError("في فيديو عم يتحضّر هلّق. جرّب بعد شوي.")
    jid = uuid.uuid4().hex[:16]
    (WORK_ROOT / jid).mkdir(parents=True, exist_ok=True)
    with LOCK:
        JOBS[jid] = {"id": jid, "lesson_id": lesson_id, "lang": lang, "status": "queued", "progress": 0, "message": "", "created": time.time()}
    return jid


def cancel_voicing(message: str) -> None:
    """A job still waiting for its voices gives way (its voices keep being made and saved for later)."""
    with LOCK:
        for j in JOBS.values():
            if j["status"] in ("queued", "voicing"):
                j.update(status="failed", progress=0, message=message, updated=time.time())


def fail(jid: str, message: str) -> None:
    _set(jid, status="failed", progress=0, message=message)


def launch(jid: str, script: Dict[str, Any], step_audio: List[bytes]) -> None:
    """step_audio: the saved MP3 of every step of plan(script), in order."""
    if not step_audio or any(not a for a in step_audio):
        return fail(jid, "كل خطوة بدها صوتها المحفوظ قبل الفيديو.")
    threading.Thread(target=_run, args=(jid, script, step_audio), daemon=True, name="nabil-lesson-video-" + jid[:6]).start()


def get(jid: str) -> Optional[Dict[str, Any]]:
    with LOCK:
        j = JOBS.get(jid)
        return None if not j else {k: v for k, v in j.items() if k != "output"}


def output(jid: str) -> Optional[Path]:
    with LOCK:
        j = JOBS.get(jid)
    if not j or j.get("status") != "done":
        return None
    p = Path(j["output"])
    return p if p.is_file() else None
