"""Arabic voice test for Ustaz Nabil: one long teaching text read by several Gemini TTS voices -> MP3 files to listen to.

Free: the Gemini API free tier lists its TTS models as "Free of charge" (AI Studio key from a project with NO billing account).
Usage:  GEMINI_API_KEY=... python3 tools/voice_test.py [out_dir]
Needs ffmpeg for MP3 (falls back to WAV). Nothing is sent anywhere else.
"""
import base64, os, subprocess, sys, wave
import httpx

MODELS = ["gemini-3.8-flash-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
VOICES = {"Sulafat": "female, warm", "Kore": "female, firm", "Charon": "male, informative", "Orus": "male, firm"}
STYLE = ("اقرأ النص التالي بصوت أستاذ لبناني دافئ وواضح يشرح لطلابه في الصف، بلهجة لبنانية خفيفة ونطق فصيح للمصطلحات، "
         "بسرعة هادئة ومع وقفات قصيرة بعد كل فكرة. انطق المصطلحات الإنكليزية والرموز الكيميائية والرياضية بوضوح كما يكتبها:")
TEXT = """يا أبطال، اليوم رح نتعرّف على المجموعات الوظيفية، يعني Functional Groups.
تخيّلوا عندنا مركّبين إلهن نفس الصيغة الجزيئية C2H6O. الأول هو الإيثانول، Ethanol، سائل بيغلي على حوالي ثمانية وسبعين درجة مئوية. والتاني هو ثنائي ميثيل الإيثر، Dimethyl ether، غاز بيغلي على سالب أربعة وعشرين درجة.
نفس الذرّات بالظبط، بس الترتيب مختلف: عند الإيثانول في مجموعة هيدروكسيل O H، وعند الإيثر في ذرّة أوكسجين بين ذرّتين كربون.
القاعدة الذهبية: دوّروا أوّل شي على الرابطة C=O، يعني كربون مرتبط بأوكسجين برابطة ثنائية. إذا كربونها مرتبط بهيدروجين، فهو Aldehyde. إذا مرتبط بذرّتين كربون، فهو Ketone. وإذا مرتبط بـ O H، فهو Carboxylic acid، متل حمض الإيثانويك CH3COOH الموجود بالخلّ.
ولمّا الحمض بيتفاعل مع كحول، منحصل على إستر وماء: CH3COOH زائد C2H5OH بيعطي CH3COOC2H5 زائد H2O. وهيدا التفاعل اسمه الأسترة، Esterification.
وبالرياضيات كمان: إذا f(x) = 2x + 3، فـ f(4) = 11، والميل هو اتنين. وجذر تسعة بيساوي تلاتة، وx تربيع ناقص أربعة بيساوي صفر بيعطي x = 2 أو x = -2.
ما تحفظوا أسماء بس؛ اقرأوا الصيغة متل القصّة، وبتعرفوا العيلة من أوّل نظرة. يلّا، بالتوفيق!"""


def synth(key, model, voice):
    body = {"contents": [{"parts": [{"text": STYLE + "\n\n" + TEXT}]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                   headers={"x-goog-api-key": key}, json=body, timeout=300)
    r.raise_for_status()
    part = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
    return base64.b64decode(part["data"]), part.get("mimeType", "")


def main():
    key = os.environ["GEMINI_API_KEY"]
    out = sys.argv[1] if len(sys.argv) > 1 else "voice-samples"
    os.makedirs(out, exist_ok=True)
    model = None
    for voice, kind in VOICES.items():
        last = None
        for m in ([model] if model else MODELS):
            try:
                pcm, mime = synth(key, m, voice)
                model = m
                break
            except httpx.HTTPStatusError as e:
                last = f"{m}: {e.response.status_code} {e.response.text[:200]}"
        else:
            print("FAILED", voice, last)
            continue
        wav = os.path.join(out, f"nabil-ar-{voice.lower()}.wav")
        with wave.open(wav, "wb") as w:          # Gemini TTS returns 24 kHz, 16-bit, mono PCM
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(pcm)
        mp3 = wav[:-4] + ".mp3"
        if subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-b:a", "96k", mp3]).returncode == 0:
            os.remove(wav)
        secs = len(pcm) / 48000
        print(f"OK {voice} ({kind}) model={model} {secs:.0f}s")
    with open(os.path.join(out, "TEXT.txt"), "w", encoding="utf-8") as f:
        f.write(f"model: {model}\n\n{STYLE}\n\n{TEXT}\n")


if __name__ == "__main__":
    main()
