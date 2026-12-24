// Micro et haut-parleur : conversion entre la fréquence du navigateur et les 8 kHz du téléphone.
const LINE = 8000, FRAME = 160;
const START = 480, MAX = 1920; // tampon de lecture : 60 ms au départ, 240 ms au plus

const sinc = (x) => (x === 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x));

class Phone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.muted = false;
    // Passe-bas à 3,6 kHz avant la descente à 8 kHz, sinon les aigus se replient dans la voix
    this.half = Math.ceil((sampleRate / LINE) * 8);
    const fc = 3600 / sampleRate, n = this.half * 2 + 1;
    this.fir = Float32Array.from({ length: n }, (_, i) =>
      2 * fc * sinc(2 * fc * (i - this.half)) * (0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (n - 1))));
    this.hist = new Float32Array(n + 128 + 1);
    this.capturePos = 0;
    this.frame = new Int16Array(FRAME);
    this.filled = 0;
    // Remontée depuis 8 kHz : sinus cardinal fenêtré, 16 points, 128 phases
    this.taps = Array.from({ length: 128 }, (_, p) => Float32Array.from({ length: 16 }, (_, i) => {
      const x = i - 7 - p / 128;
      return sinc(x) * (0.5 + 0.5 * Math.cos((Math.PI * x) / 8.5));
    }));
    this.play = new Float32Array(0);
    this.playPos = 0;
    this.playing = false;
    this.port.onmessage = ({ data }) => {
      if (data.muted !== undefined) { this.muted = data.muted; return; }
      const pcm = new Int16Array(data);
      const from = Math.max(0, Math.floor(this.playPos));
      let rest = this.play.subarray(from);
      this.playPos -= from;
      if (rest.length + pcm.length > MAX) { // trop de retard : on revient au direct
        rest = rest.subarray(rest.length + pcm.length - START);
        this.playPos = 0;
      }
      const next = new Float32Array(rest.length + pcm.length);
      next.set(rest);
      for (let i = 0; i < pcm.length; i++) next[rest.length + i] = pcm[i] / 32768;
      this.play = next;
    };
  }

  capture(input) {
    const n = input.length, len = this.fir.length, h = this.hist, step = sampleRate / LINE;
    h.copyWithin(0, n);
    h.set(input, h.length - n);
    const at = (k) => { let s = 0; for (let j = 0; j < len; j++) s += this.fir[j] * h[k + j]; return s; };
    const base = h.length - len - n;
    while (this.capturePos < n) {
      const k = Math.floor(this.capturePos), f = this.capturePos - k;
      const v = at(base + k) * (1 - f) + (f ? at(base + k + 1) * f : 0);
      this.frame[this.filled++] = this.muted ? 0 : Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
      if (this.filled === FRAME) {
        const out = this.frame.slice();
        this.port.postMessage(out.buffer, [out.buffer]);
        this.filled = 0;
      }
      this.capturePos += step;
    }
    this.capturePos -= n;
  }

  render(out) {
    const step = LINE / sampleRate, src = this.play;
    if (!this.playing) {
      if (src.length - this.playPos < START) return;
      this.playing = true;
    }
    for (let i = 0; i < out.length; i++) {
      const k = Math.floor(this.playPos);
      if (k + 16 > src.length) { this.playing = false; return; }
      const taps = this.taps[Math.floor((this.playPos - k) * 128)];
      let s = 0;
      for (let j = 0; j < 16; j++) s += taps[j] * src[k + j];
      out[i] = s;
      this.playPos += step;
    }
  }

  process([input], [output]) {
    if (input[0]) this.capture(input[0]);
    this.render(output[0]);
    return true;
  }
}
registerProcessor("phone", Phone);
