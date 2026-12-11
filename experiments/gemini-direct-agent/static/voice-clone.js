/* Arabic-only replicated voice playback. French and English remain on the existing browser voices. */
(function () {
  'use strict';
  let audio = null;
  let controller = null;
  let objectUrl = null;
  let finishCurrent = null;

  function setArabicStatus(message) {
    const node = document.getElementById('status');
    if (node && message) node.textContent = message;
  }

  function cleanup() {
    if (audio) {
      audio.onended = audio.onerror = null;
      try { audio.pause(); } catch (_) {}
      audio.removeAttribute('src');
      try { audio.load(); } catch (_) {}
    }
    audio = null;
    if (objectUrl) {
      try { URL.revokeObjectURL(objectUrl); } catch (_) {}
      objectUrl = null;
    }
    controller = null;
  }

  window.NABIL_STOP_ARABIC = function () {
    if (controller) {
      try { controller.abort(); } catch (_) {}
    }
    if (finishCurrent) {
      const finish = finishCurrent;
      finishCurrent = null;
      finish(false, 'cancelled');
    } else {
      cleanup();
    }
  };

  window.NABIL_PLAY_ARABIC = async function (text, epoch) {
    window.NABIL_STOP_ARABIC();
    const requestController = new AbortController();
    controller = requestController;
    let response;
    try {
      response = await fetch('/api/voice/tts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: String(text || '').trim() }),
        signal: requestController.signal,
        cache: 'no-store'
      });
    } catch (error) {
      if (error && error.name === 'AbortError') return { played: false, reason: 'cancelled' };
      setArabicStatus('تعذّر الاتصال بمحرك الصوت العربي.');
      return { played: false, reason: 'network-error' };
    }
    if (!response.ok) {
      let detail = '';
      try { detail = (await response.json()).detail || ''; } catch (_) {}
      setArabicStatus(response.status === 503
        ? 'صوت الأستاذ نبيل العربي لم يُفعّل بعد.'
        : 'تعذّر توليد الصوت العربي المستنسخ.');
      return { played: false, reason: detail || 'tts-error' };
    }
    let blob;
    try { blob = await response.blob(); }
    catch (_) { setArabicStatus('تعذّر استلام الصوت العربي.'); return { played: false, reason: 'audio-read-error' }; }
    if (requestController.signal.aborted) return { played: false, reason: 'cancelled' };
    if (!blob || !blob.size || (blob.type && !/audio\/(wav|x-wav)/i.test(blob.type))) {
      setArabicStatus('صيغة الصوت العربي غير صالحة.');
      return { played: false, reason: 'invalid-audio' };
    }

    objectUrl = URL.createObjectURL(blob);
    const player = new Audio(objectUrl);
    player.preload = 'auto';
    player.playsInline = true;
    audio = player;

    return await new Promise(resolve => {
      let settled = false;
      const finish = (played, reason) => {
        if (settled) return;
        settled = true;
        if (finishCurrent === finish) finishCurrent = null;
        cleanup();
        resolve({ played, reason });
      };
      finishCurrent = finish;
      player.onended = () => finish(true, 'ended');
      player.onerror = () => {
        setArabicStatus('حدث خطأ أثناء تشغيل صوت الأستاذ نبيل.');
        finish(false, 'audio-playback-error');
      };
      player.play().then(() => {
        setArabicStatus('الأستاذ نبيل يتحدث بصوته.');
      }).catch(() => {
        setArabicStatus('اضغط زر المحادثة لتمكين تشغيل الصوت على الهاتف، ثم أعد المحاولة.');
        finish(false, 'autoplay-blocked');
      });
    });
  };

  // Readiness is informational only; no Arabic system voice is selected as a fallback.
  fetch('/api/voice/status', { cache: 'no-store' }).then(r => r.ok ? r.json() : null).then(status => {
    window.NABIL_ARABIC_VOICE_STATUS = status;
  }).catch(() => {});
})();
