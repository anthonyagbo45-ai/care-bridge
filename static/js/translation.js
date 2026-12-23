/* Live speech translation captions for the video consultation.
 *
 * Captures the local microphone in ~6-second chunks, posts each chunk to
 * Care Bridge (which transcribes + translates server-side; provider keys
 * never reach the browser), shows original + English captions, and relays
 * captions to the other participant over the LiveKit data channel.
 * Nothing is stored in the browser: no localStorage, no URLs, no history.
 */
(() => {
  "use strict";
  const panel = document.getElementById("translation-panel");
  if (!panel || panel.dataset.configured !== "true") return;
  const toggle = document.getElementById("translation-toggle");
  const languageSelect = document.getElementById("translation-language");
  const consent = document.getElementById("translation-consent");
  const speakToggle = document.getElementById("translation-speak");
  const status = document.getElementById("translation-status");
  const captions = document.getElementById("translation-captions");
  const csrfInput = document.querySelector("#video-csrf input[name=csrfmiddlewaretoken]");
  if (!toggle || !csrfInput) return;
  const csrf = csrfInput.value;
  const CHUNK_MS = 6000;
  const MAX_QUEUED = 4;
  const MAX_CAPTIONS = 50;
  const LANGUAGE_NAMES = {
    auto: "Auto-detect", ha: "Hausa", ig: "Igbo",
    yo: "Yoruba", pcm: "Nigerian Pidgin", en: "English",
  };

  let room = null;
  let running = false;
  let recorder = null;
  let stream = null;
  let ownStream = false;
  let cycleTimer = null;
  let uploadChain = Promise.resolve();
  let queued = 0;

  function message(text) { status.textContent = text; }
  function refreshToggle() {
    toggle.disabled = !room && !running;
    toggle.textContent = running ? "Stop live translation" : "Start live translation";
  }

  function speak(text) {
    if (!speakToggle.checked || !("speechSynthesis" in window) || !text) return;
    const utterance = new SpeechSynthesisUtterance(text);
    const voices = window.speechSynthesis.getVoices();
    utterance.voice =
      voices.find((voice) => voice.lang && voice.lang.toLowerCase() === "en-ng") ||
      voices.find((voice) => voice.lang && voice.lang.toLowerCase().startsWith("en")) ||
      null;
    utterance.lang = utterance.voice ? utterance.voice.lang : "en-NG";
    window.speechSynthesis.speak(utterance);
  }

  function showCaption(caption, mine) {
    if (!caption.english && !caption.original) return;
    const item = document.createElement("li");
    item.className = mine ? "caption caption-mine" : "caption";
    const meta = document.createElement("small");
    meta.textContent =
      (LANGUAGE_NAMES[caption.language] || caption.language || "Speech") +
      (mine ? " · this device" : " · other participant");
    const english = document.createElement("p");
    english.className = "caption-english";
    english.textContent = caption.english || caption.original;
    item.append(meta, english);
    if (caption.original && caption.english && caption.original !== caption.english) {
      const original = document.createElement("p");
      original.className = "caption-original";
      original.textContent = caption.original;
      item.appendChild(original);
    }
    captions.appendChild(item);
    while (captions.children.length > MAX_CAPTIONS) captions.firstChild.remove();
    item.scrollIntoView({block: "nearest"});
    speak(caption.english);
  }

  async function relay(caption) {
    if (!room) return;
    try {
      const payload = new TextEncoder().encode(
        JSON.stringify({type: "carebridge-caption", ...caption})
      );
      await room.localParticipant.publishData(payload, {
        reliable: true,
        topic: "carebridge-caption",
      });
    } catch {
      message("Captions are showing here, but could not be sent to the other participant.");
    }
  }

  async function upload(blob) {
    const form = new FormData();
    const extension = blob.type.includes("mp4") ? "mp4"
      : blob.type.includes("ogg") ? "ogg" : "webm";
    form.append("audio", blob, `chunk.${extension}`);
    form.append("language", languageSelect.value);
    const response = await fetch(panel.dataset.translateUrl, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      headers: {"X-CSRFToken": csrf, "Accept": "application/json"},
      body: form,
      signal: AbortSignal.timeout(45000),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(body.error || "Live translation is unavailable right now.");
    }
    return body;
  }

  function enqueue(blob) {
    if (!blob || blob.size < 1000) return; // Silence / empty chunk.
    if (queued >= MAX_QUEUED) {
      message("Translation is behind the conversation; some speech was skipped.");
      return;
    }
    queued += 1;
    uploadChain = uploadChain
      .then(async () => {
        const caption = await upload(blob);
        if (caption.english || caption.original) {
          showCaption(caption, true);
          await relay(caption);
          if (running) message("Listening… captions appear every few seconds.");
        }
      })
      .catch((error) => {
        message(error.message || "Live translation is unavailable right now.");
        if (/not configured|consent|Join the video/.test(error.message || "")) stop();
      })
      .finally(() => { queued -= 1; });
  }

  function pickMimeType() {
    if (!window.MediaRecorder) return "";
    return [
      "audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus",
    ].find((type) => MediaRecorder.isTypeSupported(type)) || "";
  }

  async function microphoneStream() {
    // Prefer a clone of the call's microphone track so the patient speaks
    // into the same device the doctor already hears.
    if (room) {
      for (const publication of room.localParticipant.trackPublications.values()) {
        if (publication.kind === "audio" && publication.track?.mediaStreamTrack) {
          ownStream = false;
          return new MediaStream([publication.track.mediaStreamTrack.clone()]);
        }
      }
    }
    ownStream = true;
    return navigator.mediaDevices.getUserMedia({audio: true});
  }

  function recordCycle() {
    if (!running || !stream) return;
    const mimeType = pickMimeType();
    recorder = mimeType ? new MediaRecorder(stream, {mimeType}) : new MediaRecorder(stream);
    const parts = [];
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data && event.data.size) parts.push(event.data);
    });
    recorder.addEventListener("stop", () => {
      enqueue(new Blob(parts, {type: recorder.mimeType || mimeType || "audio/webm"}));
      if (running) recordCycle();
    });
    recorder.start();
    cycleTimer = window.setTimeout(() => {
      if (recorder && recorder.state !== "inactive") recorder.stop();
    }, CHUNK_MS);
  }

  async function start() {
    if (running) return;
    if (!room) { message("Join the video call first, then start live translation."); return; }
    if (!consent.checked) {
      message("Confirm the patient has consented to live translation before starting.");
      consent.focus();
      return;
    }
    if (!window.MediaRecorder || !navigator.mediaDevices) {
      message("This browser cannot capture audio for translation. The call itself is unaffected.");
      return;
    }
    try {
      stream = await microphoneStream();
    } catch {
      message("Microphone permission is needed for live translation.");
      return;
    }
    running = true;
    refreshToggle();
    languageSelect.disabled = true;
    message("Listening… captions appear every few seconds.");
    recordCycle();
  }

  function stop() {
    if (!running) { refreshToggle(); return; }
    running = false;
    window.clearTimeout(cycleTimer);
    if (recorder && recorder.state !== "inactive") recorder.stop();
    recorder = null;
    if (stream) stream.getTracks().forEach((track) => track.stop());
    stream = null;
    languageSelect.disabled = false;
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    refreshToggle();
    message("Live translation stopped. Captions above are not stored.");
  }

  toggle.addEventListener("click", () => { if (running) stop(); else void start(); });
  languageSelect.addEventListener("change", () => {
    if (languageSelect.value === "pcm") {
      message("Nigerian Pidgin support depends on the configured provider; if captions fail, try Auto-detect.");
    }
  });

  document.addEventListener("carebridge:video-connected", (event) => {
    room = event.detail.room;
    if (window.LivekitClient) {
      room.on(window.LivekitClient.RoomEvent.DataReceived, (payload, _participant, _kind, topic) => {
        if (topic !== "carebridge-caption") return;
        try {
          const caption = JSON.parse(new TextDecoder().decode(payload));
          if (caption.type === "carebridge-caption") {
            showCaption(
              {
                language: String(caption.language || ""),
                original: String(caption.original || "").slice(0, 4000),
                english: String(caption.english || "").slice(0, 4000),
              },
              false
            );
          }
        } catch { /* Ignore malformed caption data. */ }
      });
    }
    refreshToggle();
    message("Connected. Confirm patient consent, then start live translation at the bedside.");
  });
  document.addEventListener("carebridge:video-disconnected", () => {
    room = null;
    stop();
    refreshToggle();
  });
  window.addEventListener("pagehide", stop);
  refreshToggle();
})();
