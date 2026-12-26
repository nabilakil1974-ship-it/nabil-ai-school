// The «📖 نص» panel in the real blue Nabil page, with a pretend microphone and pretend server answers.
const {chromium} = require('/home/claude/nabil-digital-executive-agent/node_modules/playwright-core'), fs = require('fs'), path = require('path');
const S = '/home/claude/nabilakil1974-ship-it/nabil-ai-school/experiments/gemini-direct-agent/static';
const assert = (c, m) => { if (!c) { console.error('FAIL:', m); process.exit(1); } };
function wav(sec) { const sr = 8000, n = Math.round(sr * sec), b = Buffer.alloc(44 + n * 2); b.write('RIFF', 0); b.writeUInt32LE(36 + n * 2, 4); b.write('WAVEfmt ', 8); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(sr, 24); b.writeUInt32LE(sr * 2, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write('data', 36); b.writeUInt32LE(n * 2, 40); return b; }
(async () => {
  const br = await chromium.launch({executablePath: '/opt/pw-browsers/chromium-1243/chrome-linux64/chrome', args: ['--no-sandbox', '--autoplay-policy=no-user-gesture-required']});
  const p = await br.newPage({viewport: {width: 420, height: 860}});
  const tts = []; let dictBody = null;
  await p.addInitScript(() => {
    class FakeSR { constructor() { window.__sr = this; this.lang = ''; } start() { window.__srOn = (window.__srOn || 0) + 1; window.__srLang = this.lang; } abort() { window.__srOn = 0; } stop() { this.abort(); } }
    window.SpeechRecognition = window.webkitSpeechRecognition = FakeSR;
    // what the student says: final pieces, one after the other
    window.__say = t => { const r = window.__sr; const res = [[{transcript: t}]]; res[0].isFinal = true; r && r.onresult && r.onresult({resultIndex: 0, results: res}); };
  });
  await p.route('**/*', async r => {
    const u = new URL(r.request().url());
    if (u.pathname === '/' ) return r.fulfill({contentType: 'text/html', body: fs.readFileSync(S + '/index.html')});
    if (u.pathname.startsWith('/static/')) { const f = path.join(S, u.pathname.slice(8)); return fs.existsSync(f) ? r.fulfill({path: f}) : r.fulfill({status: 404, body: ''}); }
    if (u.pathname === '/api/tts') { tts.push(u.searchParams.get('t')); return r.fulfill({contentType: 'audio/wav', body: wav(0.3)}); }
    if (u.pathname === '/api/reading/read') return r.fulfill({json: {ok: true, lang: 'ar', title: 'الاستقلال', text: 'نال لبنان استقلاله سنة ألف وتسعمئة وثلاث وأربعين. وكان ذلك يوماً عظيماً.'}});
    if (u.pathname === '/api/reading/dictation') { dictBody = JSON.parse(r.request().postData()); return r.fulfill({json: {ok: true, written: '', mistakes: [{expected: 'استقلاله', written: 'استقلالو', kind: 'إملاء', tip: 'الهاء ضمير'}], unclear: [], score: 9, feedback: 'شاطر كتير!'}}); }
    if (u.pathname.startsWith('/api/')) return r.fulfill({json: {}});
    return r.fulfill({status: 404, body: ''});
  });
  await p.goto('http://nabil.test/?embed=1'); await p.waitForTimeout(600);
  // the button and the panel
  await p.click('#rdBtn'); assert(await p.isVisible('#rd'), 'panel opens');
  // a photo → the text
  await p.setInputFiles('#rdFile', {name: 'page.png', mimeType: 'image/png', buffer: fs.readFileSync('/tmp/show1.png')});
  await p.waitForFunction(() => document.querySelectorAll('#rdText .w').length > 5, null, {timeout: 8000});
  const n = await p.$$eval('#rdText .w', e => e.length); assert(n === 12, 'words ' + n);
  // «اقرالي»: sentence by sentence
  tts.length = 0; await p.click('#rdRead'); await p.waitForFunction(() => /خلصت القراءة/.test(document.querySelector('#rdSay').textContent), null, {timeout: 10000});
  assert(tts.length === 2 && /^نال لبنان/.test(tts[0]) && /^وكان/.test(tts[1]), 'read in 2 sentences: ' + JSON.stringify(tts));
  // «سمّعلي»: one word wrong, one skipped
  tts.length = 0; await p.click('#rdListen'); assert(await p.evaluate(() => window.__srLang) === 'ar-LB', 'listens in Arabic');
  await p.evaluate(() => window.__say('نال لبنان استقلالو سنة ألف وتسعمية وثلاث وأربعين'));
  await p.evaluate(() => window.__say('وكان يوما عظيما'));
  await p.click('#rdDone'); await p.waitForTimeout(400);
  const marks = await p.$$eval('#rdText .w', e => e.map(x => x.className.replace('w', '').trim()));
  console.log('marks', marks.join(','));
  assert(marks.filter(x => x === 'ok').length >= 9, 'most words ok'); assert(marks.includes('miss'), 'skipped word marked (ذلك)');
  assert(/من الكلمات صح/.test(await p.textContent('#rdRep')), 'report'); assert(tts.length === 1, 'spoken feedback');
  // «استظهار»: text hidden; stuck → the next words are given
  await p.click('#rdRecite'); let hid = await p.$$eval('#rdText .hid', e => e.length); assert(hid === 12, 'all hidden ' + hid);
  await p.evaluate(() => window.__say('نال لبنان استقلاله'));
  hid = await p.$$eval('#rdText .hid', e => e.length); assert(hid === 9, 'three said: ' + hid);
  tts.length = 0; await p.click('#rdNext'); await p.waitForTimeout(500);
  assert(/^سنة ألف/.test(tts[0] || ''), 'hint says the next words: ' + tts[0]);
  assert(await p.$$eval('#rdText .hint', e => e.length) === 2, 'two hinted');
  await p.evaluate(() => window.__say('وتسعمئة وثلاث وأربعين وكان ذلك يوماً عظيماً'));
  await p.waitForFunction(() => /من الكلمات صح/.test(document.querySelector('#rdRep').textContent) && document.querySelector('#rdRep').style.display === 'block', null, {timeout: 5000});
  assert(/ذكّرتك فيها \(2\)/.test(await p.textContent('#rdRep')), 'report counts the hints');
  // «إملاء»: piece by piece, «كمّل» by voice, then the photo of the notebook
  tts.length = 0; await p.click('#rdDict'); await p.waitForFunction(() => /القطعة 1/.test(document.querySelector('#rdSay').textContent), null, {timeout: 8000});
  await p.waitForTimeout(2500); const first = tts.slice(1); assert(first.length === 2 && first[0] === first[1], 'each piece said twice: ' + JSON.stringify(tts));
  await p.evaluate(() => window.__say('كمّل')); await p.waitForFunction(() => /القطعة 2/.test(document.querySelector('#rdSay').textContent), null, {timeout: 8000});
  for (let k = 0; k < 6; k++) { await p.waitForTimeout(2300); if (/خلص الإملاء/.test(await p.textContent('#rdSay'))) break; await p.evaluate(() => window.__say('كمّل')); }
  await p.waitForFunction(() => /خلص الإملاء/.test(document.querySelector('#rdSay').textContent), null, {timeout: 8000});
  await p.click('#rdDone'); await p.setInputFiles('#rdFile', {name: 'nb.png', mimeType: 'image/png', buffer: fs.readFileSync('/tmp/show1.png')});
  await p.waitForFunction(() => /العلامة: 9/.test(document.querySelector('#rdRep').textContent), null, {timeout: 8000});
  assert(dictBody && /نال لبنان/.test(dictBody.original), 'original text sent with the photo');
  // typing «سمّعلي» in the chat opens it
  await p.click('#rdX'); await p.fill('#typed', 'سمّعلي'); await p.click('#send'); await p.waitForTimeout(300);
  assert(await p.isVisible('#rd'), 'typed «سمّعلي» opens the panel');
  assert(!(await p.isVisible('#rdModes')) && await p.isVisible('#rdRun'), 'only the running buttons show');
  await p.screenshot({path: '/tmp/rd/shot.png'});
  console.log('PASS: «📖 نص» — photo → text; read aloud by sentence; listening marks wrong and skipped words; recite hidden with hints; dictation twice per piece, «كمّل» by voice, notebook photo corrected; «سمّعلي» typed opens it');
  await br.close();
})().catch(e => { console.error(e); process.exit(1); });
