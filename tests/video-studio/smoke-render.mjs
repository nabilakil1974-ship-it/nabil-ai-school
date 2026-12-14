import { mkdtemp, mkdir, writeFile, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const root = resolve(new URL(".", import.meta.url).pathname, "../..");
// Import the TypeScript source through Bun. The pinned package exports its
// source entry for Bun but points Node at source .js specifiers that do not exist.
const { createRenderJob, executeRenderJob } = await import("../../vendor/hyperframes/packages/producer/src/index.ts");
const project = await mkdtemp(join(tmpdir(), "nabil-hf-smoke-"));
const audioDir = join(project, "audio");
await mkdir(audioDir, { recursive: true });

// A short PCM WAV test signal proves the complete audio mux path without
// depending on a paid TTS provider or a machine-specific speech voice.
const sampleRate = 48000;
const seconds = 3;
const samples = sampleRate * seconds;
const pcm = Buffer.alloc(samples * 2);
for (let i = 0; i < samples; i++) {
  const envelope = Math.min(1, i / 1200, (samples - i) / 2400);
  const value = Math.round(Math.sin((2 * Math.PI * 440 * i) / sampleRate) * 0.18 * envelope * 32767);
  pcm.writeInt16LE(value, i * 2);
}
const wav = Buffer.alloc(44 + pcm.length);
wav.write("RIFF", 0); wav.writeUInt32LE(36 + pcm.length, 4); wav.write("WAVE", 8);
wav.write("fmt ", 12); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
wav.writeUInt16LE(1, 22); wav.writeUInt32LE(sampleRate, 24);
wav.writeUInt32LE(sampleRate * 2, 28); wav.writeUInt16LE(2, 32);
wav.writeUInt16LE(16, 34); wav.write("data", 36); wav.writeUInt32LE(pcm.length, 40);
pcm.copy(wav, 44);
await writeFile(join(audioDir, "proof.wav"), wav);

const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<style>
html,body{margin:0;width:1280px;height:720px;background:#101827;color:#fff;font-family:Arial,sans-serif}
#root{position:relative;width:1280px;height:720px;overflow:hidden}
.panel{position:absolute;left:100px;top:110px;width:1080px;height:500px;border:3px solid #42c7f5;border-radius:32px;display:flex;flex-direction:column;align-items:center;justify-content:center}
h1{font-size:64px;margin:0 0 28px}p{font-size:34px;color:#9fe7ff;margin:0}
</style></head><body>
<div id="root" data-composition-id="nabil-smoke" data-start="0" data-duration="3" data-width="1280" data-height="720" data-no-timeline>
<section class="panel"><h1>NABIL AI</h1><p>HTML + Audio → MP4</p></section>
<audio class="clip" src="audio/proof.wav" data-start="0" data-duration="3" data-track-index="0"></audio>
</div></body></html>`;
await writeFile(join(project, "index.html"), html);
const output = resolve(root, "nabil-video-smoke.mp4");
const job = createRenderJob({ fps: 24, quality: "draft", format: "mp4" });
await executeRenderJob(job, project, output, (current, message) => {
  console.log(`[NABIL VIDEO SMOKE] ${Math.round(current.progress)}% ${message}`);
});
const info = await stat(output);
if (info.size < 10000) throw new Error(`MP4 output too small: ${info.size} bytes`);
console.log(`NABIL_MP4_SMOKE_OK path=${output} bytes=${info.size}`);
