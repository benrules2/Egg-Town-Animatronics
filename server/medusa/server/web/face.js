// A virtual head, drawn from a printed head's pictures: the cutout face with its
// white background made see-through, the eye window swapped for the closed or
// surprised frame, and a ventriloquist's-dummy jaw (the strip below the mouth
// line, between the jaw's edges) that drops open over a dark mouth.
// Used by the Print tab's preview and the stage (/stage).

// What a virtual head is, for its hello (see docs/server-spec.md §4.2b): drawn,
// so nothing it does makes a sound the room's mics would hear, and nothing to
// calibrate.
const FACE_BODY = {
  kind: "face",
  parts: { jaw: { type: "virtual", noisy: false },
           eyes: { type: "virtual", noisy: false, poses: ["open", "blink", "surprised"] } },
};

// Near-white pixels joined to the photo's edge are background.
const BG_LUMA = 228;
// How far the jaw drops when fully open: this much of the face's height, but
// no more than this much of the jaw itself.
const JAW_DROP = 0.085, JAW_DROP_MAX = 0.4;

function luma(px, i) { return 0.299 * px[i] + 0.587 * px[i + 1] + 0.114 * px[i + 2]; }

// The face on a transparent background, cropped to the head: {canvas, x, y}
// where (x, y) is the crop's corner in the photo.
function cutBackground(img) {
  const w = img.naturalWidth, h = img.naturalHeight;
  const c = document.createElement("canvas");
  c.width = w; c.height = h;
  const g = c.getContext("2d", { willReadFrequently: true });
  g.fillStyle = "#fff"; g.fillRect(0, 0, w, h);
  g.drawImage(img, 0, 0);
  const data = g.getImageData(0, 0, w, h), px = data.data;
  // Flood fill from the edges through near-white.
  const gone = new Uint8Array(w * h), stack = [];
  const push = (p) => { if (!gone[p] && luma(px, p * 4) >= BG_LUMA) { gone[p] = 1; stack.push(p); } };
  for (let x = 0; x < w; x++) { push(x); push((h - 1) * w + x); }
  for (let y = 0; y < h; y++) { push(y * w); push(y * w + w - 1); }
  while (stack.length) {
    const p = stack.pop(), x = p % w;
    if (x > 0) push(p - 1);
    if (x < w - 1) push(p + 1);
    if (p >= w) push(p - w);
    if (p < w * (h - 1)) push(p + w);
  }
  let x0 = w, y0 = h, x1 = 0, y1 = 0;
  for (let p = 0; p < w * h; p++) {
    const i = p * 4;
    if (gone[p]) { px[i + 3] = 0; continue; }
    const x = p % w, y = (p - x) / w;
    // Pale pixels along the edge fade out, so there's no white halo.
    const edge = (x > 0 && gone[p - 1]) || (x < w - 1 && gone[p + 1]) || (y > 0 && gone[p - w]) || (y < h - 1 && gone[p + w]);
    if (edge) px[i + 3] = Math.round(255 * Math.min(1, Math.max(0.15, (250 - luma(px, i)) / 45)));
    if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
  }
  if (x1 < x0) throw new Error("that face is blank");
  g.putImageData(data, 0, 0);
  const out = document.createElement("canvas");
  out.width = x1 - x0 + 1; out.height = y1 - y0 + 1;
  out.getContext("2d").drawImage(c, -x0, -y0);
  return { canvas: out, x: x0, y: y0 };
}

class FaceRig {
  // images: {face, closed, surprised} (loaded <img>s); window: the eye window
  // and jaw: [x0, mouth y, x1] or [x0, mouth y, x1, jaw bottom y] (else the jaw
// runs down to the chin), both in the face photo's pixels.
  constructor(images, window, jaw) {
    const base = cutBackground(images.face);
    this.w = base.canvas.width; this.h = base.canvas.height;
    const [wx0, wy0, wx1, wy1] = window.map((v, i) => v - (i % 2 ? base.y : base.x));
    // Each pose is the whole face, its eye window swapped, trimmed to the head's outline.
    this.poses = { open: base.canvas };
    for (const pose of ["closed", "surprised"]) {
      const c = document.createElement("canvas");
      c.width = this.w; c.height = this.h;
      const g = c.getContext("2d");
      g.drawImage(base.canvas, 0, 0);
      g.drawImage(images[pose], wx0, wy0, wx1 - wx0, wy1 - wy0);
      g.globalCompositeOperation = "destination-in";
      g.drawImage(base.canvas, 0, 0);
      this.poses[pose] = c;
    }
    this.poses.blink = this.poses.closed;
    this.origin = [base.x, base.y];
    this.setJaw(jaw);
  }

  setJaw(jaw) {
    const [ox, oy] = this.origin;
    const y = Math.min(this.h - 1, Math.max(1, jaw[1] - oy));
    const bottom = jaw.length > 3 ? Math.min(this.h, Math.max(y + 1, jaw[3] - oy)) : this.h;
    this.jaw = [Math.max(0, jaw[0] - ox), y, Math.min(this.w, jaw[2] - ox), bottom];
    this.drop = Math.min(this.h * JAW_DROP, (bottom - y) * JAW_DROP_MAX);
  }

  // Draws the head fitted into w x h of `g`: jaw 0..1 open, eyes "open",
  // "blink"/"closed" or "surprised", tilt in radians (about the chin).
  draw(g, w, h, { jaw = 0, eyes = "open", tilt = 0 } = {}) {
    // Room for the most any jaw could drop, so the head keeps its size and
    // place wherever its mouth line is.
    const room = this.h * JAW_DROP;
    const scale = Math.min(w / this.w, h / (this.h + room)) * 0.94;
    const pic = this.poses[eyes] || this.poses.open;
    const [x0, y, x1, y2] = this.jaw, drop = this.drop * Math.max(0, Math.min(1, jaw));
    g.save();
    g.translate(w / 2, (h + (this.h + room) * scale) / 2 - room * scale);
    g.rotate(tilt);
    g.scale(scale, scale);
    g.translate(-this.w / 2, -this.h);
    g.drawImage(pic, 0, 0);
    if (drop > 0.5) {
      // The mouth, darker towards the top where the upper lip shades it.
      const mouth = g.createLinearGradient(0, y, 0, y + drop);
      mouth.addColorStop(0, "#120607"); mouth.addColorStop(1, "#4a1518");
      g.fillStyle = mouth;
      g.fillRect(x0, y, x1 - x0, drop + 1);
      g.drawImage(pic, x0, y, x1 - x0, y2 - y, x0, y + drop, x1 - x0, y2 - y);
    }
    g.restore();
  }
}

function loadFaceImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("couldn't load a face picture"));
    img.src = src;
  });
}

// A canvas sized to its box at the screen's pixel density; returns its 2D
// context and size in CSS pixels, or null when it isn't laid out.
function fitCanvas(c) {
  const r = c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  if (!r.width || !r.height) return null;
  const w = Math.round(r.width * dpr), h = Math.round(r.height * dpr);
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, r.width, r.height);
  return { g, w: r.width, h: r.height };
}
