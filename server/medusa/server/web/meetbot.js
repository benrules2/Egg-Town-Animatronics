// A head in a Google Meet call as a member of its own (see meetbot.py, which
// opens the call in Chrome and adds this to the page before Meet's own code).
//
// Its mic and camera are swapped for the head: getUserMedia hands Meet the
// head's voice and its animated face (face.js, on a canvas). What the call
// says (every other member's audio, from Meet's peer connections) goes to the
// server as this head's mic, so the head joins the room like any other: same
// WebSocket, same messages as a stage head (stage.html).
//
// Settings come from meetbot.py as window.__MEDUSA: {device_id, title, ws,
// face: {window, jaw} | null, images: {face, closed, surprised} (data URLs)}.
(() => {
  if (window.top !== window || location.hostname !== "meet.google.com" || !window.__MEDUSA) return;
  const cfg = window.__MEDUSA;
  const MIC_RATE = 16000, MIC_FRAME = 640;
  const PLAY_LEAD_S = 0.15, SURPRISE_MS = 1500, BLINK_MS = 200;
  const W = 640, H = 480, FPS = 25;
  const say = (...a) => console.log("[medusa]", ...a);

  const audio = new AudioContext();
  const voice = audio.createMediaStreamDestination();
  const canvas = document.createElement("canvas");
  canvas.width = W; canvas.height = H;
  const camera = canvas.captureStream(FPS);

  // --- Meet's mic and camera: the head ---

  const media = navigator.mediaDevices;
  const devices = [
    { deviceId: "medusa-voice", groupId: "medusa", kind: "audioinput", label: `${cfg.title} (voice)` },
    { deviceId: "medusa-face", groupId: "medusa", kind: "videoinput", label: `${cfg.title} (face)` },
    { deviceId: "default", groupId: "medusa", kind: "audiooutput", label: "Default" },
  ].map((d) => ({ ...d, toJSON() { return d; } }));
  media.enumerateDevices = async () => devices;
  media.getUserMedia = async (want = {}) => {
    if (audio.state !== "running") audio.resume();
    const tracks = [];
    if (want.audio) tracks.push(voice.stream.getAudioTracks()[0].clone());
    if (want.video) tracks.push(camera.getVideoTracks()[0].clone());
    say("gave Meet", tracks.map((t) => t.kind).join(" and ") || "nothing");
    return new MediaStream(tracks);
  };

  // --- Its ears: everyone else on the call ---

  const ear = audio.createGain();
  const keep = [];  // Chrome only plays a remote track into Web Audio while an element holds it
  function hear(track) {
    const stream = new MediaStream([track]);
    const el = new Audio();
    el.muted = true; el.srcObject = stream; el.play().catch(() => {});
    keep.push(el);
    audio.createMediaStreamSource(stream).connect(ear);
    say("hearing a call audio track");
  }
  const Peer = window.RTCPeerConnection;
  window.RTCPeerConnection = function (...args) {
    const pc = new Peer(...args);
    pc.addEventListener("track", (e) => e.track.kind === "audio" && hear(e.track));
    return pc;
  };
  window.RTCPeerConnection.prototype = Peer.prototype;
  Object.setPrototypeOf(window.RTCPeerConnection, Peer);

  const WORKLET = `
class Down extends AudioWorkletProcessor {
  constructor() { super(); this.step = sampleRate / ${MIC_RATE}; this.t = 0; this.sum = 0; this.n = 0;
                  this.out = new Int16Array(${MIC_FRAME}); this.k = 0; }
  process(inputs) {
    const ch = inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.sum += ch[i]; this.n++; this.t++;
      if (this.t < this.step) continue;
      this.t -= this.step;
      this.out[this.k++] = Math.max(-32768, Math.min(32767, this.sum / this.n * 32767));
      this.sum = 0; this.n = 0;
      if (this.k === this.out.length) {
        this.port.postMessage(this.out.buffer, [this.out.buffer]);
        this.out = new Int16Array(${MIC_FRAME}); this.k = 0;
      }
    }
    return true;
  }
}
registerProcessor("down", Down);`;
  const url = URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" }));
  audio.audioWorklet.addModule(url).then(() => {
    const down = new AudioWorkletNode(audio, "down");
    // Half duplex, as a head: nothing goes in while it's talking.
    down.port.onmessage = (e) => { if (!playing()) send(e.data); };
    const silent = audio.createGain();
    silent.gain.value = 0;
    ear.connect(down).connect(silent).connect(audio.destination);
  });

  // --- The room: the head's WebSocket ---

  let ws = null, reply = null, sources = [], events = [], doneAt = null;
  let jaw = 0, jawTarget = 0, eyes = "open", eyesUntil = 0;
  const playing = () => !!reply || doneAt !== null;
  const send = (msg) => ws && ws.readyState === WebSocket.OPEN && ws.send(msg instanceof ArrayBuffer ? msg : JSON.stringify(msg));

  function connect() {
    ws = new WebSocket(cfg.ws);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      send({ type: "hello", protocol: 1, device_id: cfg.device_id,
             mic: { sample_rate: MIC_RATE, format: "s16le", channels: 1, frame_samples: MIC_FRAME },
             speaker_buffer_bytes: 65536, full_duplex: false, features: ["drive", "jaw_track"], body: FACE_BODY });
      send({ type: "listening" });
      say("joined the room as", cfg.device_id);
    };
    ws.onmessage = (e) => (typeof e.data === "string" ? control(JSON.parse(e.data)) : frame(e.data));
    ws.onclose = (e) => {
      stopAudio();
      say("room connection closed", e.code);
      if (e.code !== 4000 && e.code !== 4003) setTimeout(connect, 2000);  // replaced or refused: stay out
    };
  }

  function control(msg) {
    if (msg.type === "audio_start") {
      stopAudio();
      reply = { rate: msg.sample_rate, jawS: (msg.jaw_ms || 20) / 1000, track: "jaw_ms" in msg,
                at: audio.currentTime + PLAY_LEAD_S };
    } else if (msg.type === "audio_end") {
      if (reply) doneAt = reply.at;
      reply = null;
    } else if (msg.type === "audio_cancel") {
      stopAudio();
      send({ type: "listening" });
    } else if (msg.type === "eyes") {
      setEyes(msg.pose, msg.ms);
    }
  }

  // [n][cue][n jaw percents][PCM] when tracked, else just PCM (as stage.html).
  function frame(buf) {
    const r = reply;
    if (!r) return;
    const bytes = new Uint8Array(buf);
    let offset = 0, cue = 0, jaws = [];
    if (r.track) { const n = bytes[0]; cue = bytes[1]; jaws = Array.from(bytes.subarray(2, 2 + n)); offset = 2 + n; }
    const pcm = new Int16Array(buf.slice(offset, offset + ((bytes.length - offset) & ~1)));
    if (!pcm.length) return;
    if (r.at < audio.currentTime + 0.02) r.at = audio.currentTime + 0.05;
    const clip = audio.createBuffer(1, pcm.length, r.rate), ch = clip.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    const src = audio.createBufferSource();
    src.buffer = clip;
    src.connect(voice);
    src.start(r.at);
    src.onended = () => (sources = sources.filter((s) => s !== src));
    sources.push(src);
    if (cue === 1) events.push({ t: r.at, eyes: "surprised", ms: SURPRISE_MS });
    else if (cue === 2) events.push({ t: r.at, eyes: "blink", ms: BLINK_MS });
    jaws.forEach((pct, i) => events.push({ t: r.at + i * r.jawS, jaw: pct / 100 }));
    r.at += clip.duration;
  }

  function stopAudio() {
    for (const s of sources) { try { s.stop(); } catch {} }
    sources = []; events = []; reply = null; doneAt = null; jawTarget = 0;
  }

  function setEyes(pose, ms) {
    eyes = pose;
    eyesUntil = ms ? audio.currentTime + ms / 1000 : 0;
  }

  // --- The face: drawn on a timer (a background page gets few animation frames) ---

  let rig = null;
  if (cfg.face && cfg.images) {
    Promise.all(["face", "closed", "surprised"].map((f) => loadFaceImage(cfg.images[f])))
      .then(([face, closed, surprised]) => { rig = new FaceRig({ face, closed, surprised }, cfg.face.window, cfg.face.jaw); })
      .catch((e) => say("couldn't load the face", e.message));
  }
  const g = canvas.getContext("2d");
  let phase = Math.random() * 100, last = performance.now();
  setInterval(() => {
    const t = performance.now(), dt = Math.min(0.1, (t - last) / 1000);
    last = t;
    const now = audio.currentTime;
    while (events.length && events[0].t <= now) {
      const ev = events.shift();
      if ("jaw" in ev) jawTarget = ev.jaw; else setEyes(ev.eyes, ev.ms);
    }
    if (eyesUntil && now >= eyesUntil) { eyes = "open"; eyesUntil = 0; }
    if (doneAt !== null && now >= doneAt) {
      doneAt = null; jawTarget = 0;
      send({ type: "playback_done" });
      send({ type: "listening" });
    }
    jaw += (jawTarget - jaw) * Math.min(1, dt * 28);
    phase += dt;
    const bg = g.createRadialGradient(W / 2, H * 0.4, 0, W / 2, H * 0.4, W * 0.7);
    bg.addColorStop(0, "#2b2620"); bg.addColorStop(1, "#0d0c0b");
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.fillStyle = bg; g.fillRect(0, 0, W, H);
    if (rig) {
      const tilt = Math.sin(phase * 0.7) * 0.018 + Math.sin(phase * 1.9) * 0.006 + jaw * 0.025;
      rig.draw(g, W, H, { jaw, eyes, tilt });
    } else {
      // No face yet (or none made): its initial, and a mouth that moves.
      g.fillStyle = "#ecebe6"; g.textAlign = "center"; g.textBaseline = "middle";
      g.font = "600 150px system-ui, sans-serif";
      g.fillText((cfg.title[0] || "?").toUpperCase(), W / 2, H * 0.42);
      g.fillStyle = "#e5675a";
      g.fillRect(W / 2 - 60, H * 0.72, 120, 8 + jaw * 50);
    }
  }, 1000 / FPS);

  connect();
  say("ready as", cfg.title);
})();
