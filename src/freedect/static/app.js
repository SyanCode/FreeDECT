const $ = (id) => document.getElementById(id);
const device = (() => {
  const ua = navigator.userAgent;
  const os = [["Android", "Android"], ["iPhone", "iPhone"], ["Windows", "Windows"], ["Mac", "Mac"], ["Linux", "Linux"]].find(([k]) => ua.includes(k));
  return os ? `appareil ${os[1]}` : "un autre appareil";
})();

let ws, state = { call: null }, audio, ctx, ring, clock, bye = "", byeTimer;

// ---------------------------------------------------------------- liaison

function connect() {
  ws = new WebSocket(`${location.origin.replace("http", "ws")}/ws?nom=${encodeURIComponent(device)}`);
  ws.binaryType = "arraybuffer";
  ws.onmessage = ({ data }) => {
    if (typeof data !== "string") return audio?.node.port.postMessage(data, [data]);
    const m = JSON.parse(data);
    if (m.t === "state") update(m);
    else if (m.t === "history") history(m.calls);
    else if (m.t === "error") { fail(m.text); if (!state.call?.mine) closeAudio(); }
    else if (m.t === "end") farewell(m.reason);
  };
  ws.onclose = (e) => {
    if (e.code === 1008) return location.reload();
    update({ ...state, online: false, lostLink: true, call: null });
    setTimeout(connect, 1500);
  };
}

const send = (m) => ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify(m));

function fail(text) {
  $("error").textContent = text;
  if (text) setTimeout(() => { if ($("error").textContent === text) $("error").textContent = ""; }, 6000);
}

function farewell(reason) {
  bye = `Appel terminé : ${reason}`;
  clearTimeout(byeTimer);
  byeTimer = setTimeout(() => { bye = ""; render(); }, 5000);
}

// ---------------------------------------------------------------- audio

async function context() {
  ctx ??= new AudioContext({ latencyHint: "interactive" });
  if (ctx.state !== "running") await ctx.resume();
  return ctx;
}

let opening;
function openAudio() {
  return (opening ??= start().catch((e) => { opening = null; throw e; }));
}

async function start() {
  if (!navigator.mediaDevices) throw new Error("Le micro exige une page en HTTPS (ou localhost).");
  const c = await context();
  let mic;
  try {
    mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
  } catch {
    throw new Error("Micro inaccessible : autorise-le dans le navigateur.");
  }
  await c.audioWorklet.addModule("/static/worklet.js");
  const node = new AudioWorkletNode(c, "phone", { outputChannelCount: [1] });
  const source = c.createMediaStreamSource(mic), scope = c.createAnalyser();
  scope.fftSize = 2048;
  source.connect(node).connect(scope).connect(c.destination);
  node.port.onmessage = ({ data }) => ws.readyState === WebSocket.OPEN && state.call?.mine && ws.send(data);
  audio = { mic, node, source, scope };
  mute(false);
  draw();
}

function closeAudio() {
  if (!audio) return;
  audio.mic.getTracks().forEach((t) => t.stop());
  audio.source.disconnect(); audio.node.disconnect(); audio.scope.disconnect();
  audio = opening = null;
}

function mute(on) {
  audio?.node.port.postMessage({ muted: on });
  $("mute").setAttribute("aria-pressed", on);
  $("mute").textContent = on ? "Rétablir le micro" : "Couper le micro";
}

function beep(freqs, at, length, level = 0.12) {
  const gain = ctx.createGain();
  gain.gain.setValueAtTime(0, at);
  gain.gain.linearRampToValueAtTime(level, at + 0.02);
  gain.gain.setValueAtTime(level, at + length - 0.03);
  gain.gain.linearRampToValueAtTime(0, at + length);
  gain.connect(ctx.destination);
  for (const f of freqs) {
    const o = ctx.createOscillator();
    o.frequency.value = f; o.connect(gain); o.start(at); o.stop(at + length);
  }
}

function ringing(on) {
  if (!on) { clearInterval(ring); ring = null; return; }
  if (ring || ctx?.state !== "running") return;
  const play = () => { for (let i = 0; i < 8; i++) beep([i % 2 ? 880 : 1108], ctx.currentTime + i * 0.09, 0.09); };
  play();
  ring = setInterval(play, 2600);
}

function draw() {
  const canvas = $("wave"), g = canvas.getContext("2d"), data = new Uint8Array(1024);
  g.clearRect(0, 0, canvas.width, canvas.height);
  if (!audio) return;
  audio.scope.getByteTimeDomainData(data);
  g.strokeStyle = getComputedStyle($("screen")).color;
  g.lineWidth = 3;
  g.beginPath();
  data.forEach((v, i) => g.lineTo((i / 1023) * canvas.width, (v / 255) * canvas.height));
  g.stroke();
  requestAnimationFrame(draw);
}

// ---------------------------------------------------------------- affichage

const pretty = (n) => (/^0\d{9}$/.test(n) ? n.replace(/(..)(?=.)/g, "$1 ") : n || "Numéro masqué");
const span = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;

function update(next) {
  const before = state.call;
  state = next;
  if (next.call) { next.since = Date.now() - next.call.seconds * 1000; bye = ""; }
  if (next.call?.phase === "ringing" && !before) alertUser(next.call);
  ringing(next.call?.phase === "ringing");
  if (before?.mine && !next.call?.mine) closeAudio();
  clearInterval(clock);
  if (next.call?.phase === "active") clock = setInterval(render, 1000);
  render();
}

function alertUser(call) {
  if (document.hidden && window.Notification?.permission === "granted") {
    const n = new Notification("Appel sur le fixe", { body: call.name || pretty(call.number), tag: "freedect" });
    n.onclick = () => { focus(); n.close(); };
  }
}

function render() {
  const c = state.call, phase = c?.phase ?? "idle";
  $("line").textContent = state.lostLink ? "Serveur injoignable, nouvel essai…" :
    state.demo ? "Ligne simulée" : state.online ? "Ligne prête" : "Passerelle silencieuse";
  $("line").className = state.online ? "on" : "";
  $("screen").dataset.phase = phase;
  document.title = phase === "ringing" ? `${c.name || pretty(c.number)} appelle` : "FreeDECT";
  $("number").hidden = !!c;
  $("who").hidden = !c;
  $("who").textContent = c ? c.name || pretty(c.number) : "";
  $("phase").textContent = {
    idle: bye, ringing: "Appel entrant", dialing: "Appel en cours…", voicemail: "Le répondeur a pris l'appel",
    active: c?.mine ? "En ligne" : c?.on ? `En ligne sur ${c.on}` : "En attente de reprise",
  }[phase];
  $("detail").textContent = !c ? "" : phase === "active" ? span(Math.floor((Date.now() - state.since) / 1000)) :
    c.telemarketing ? "Démarchage probable" : c.name ? pretty(c.number) : "";
  const green = { idle: "Appeler", ringing: "Décrocher", voicemail: "Prendre l'appel", active: "Reprendre ici" }[phase];
  $("green").hidden = !green || c?.mine || (phase === "idle" && state.dial === "off");
  $("green").textContent = green ?? "";
  $("green").disabled = state.lostLink;
  $("red").hidden = !c || (!c.mine && !!c.on);
  $("red").textContent = phase === "ringing" ? "Refuser" : "Raccrocher";
  $("mute").hidden = !(c?.mine && phase === "active");
  $("logout").hidden = state.demo;
  $("simulate").hidden = !state.demo || !!c;
}

const OUTCOME = { answered: "Répondu", missed: "Manqué", voicemail: "Message", failed: "Sans réponse" };

function el(tag, props = {}, ...children) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children);
  return e;
}

function history(calls) {
  $("empty").hidden = calls.length > 0;
  $("history").replaceChildren(...calls.map((c) => {
    const title = el("strong", { textContent: c.name || pretty(c.number) });
    const when = new Date(c.started * 1000).toLocaleString("fr-FR", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const meta = [c.outgoing ? "Appel émis" : OUTCOME[c.outcome], c.outgoing && c.outcome === "failed" && "sans réponse",
      c.outcome === "answered" && span(c.seconds), when].filter(Boolean).join(", ");
    const tools = el("div", { className: "tools" });
    if (c.number) {
      tools.append(
        el("button", { textContent: "Rappeler", onclick: () => { if (!state.call) { $("number").value = c.number; dial(); } } }),
        el("button", { textContent: c.name ? "Renommer" : "Nommer", onclick: () => rename(c, title) }));
    }
    tools.append(el("button", { textContent: "Effacer", onclick: () => send({ t: "delete", id: c.id }) }));
    const li = el("li", { className: c.outcome }, title, el("span", { className: "meta", textContent: meta }), tools);
    if (c.voicemail) li.append(el("audio", { controls: true, preload: "none", src: `/messages/${c.id}.wav` }));
    return li;
  }));
}

function rename(call, title) {
  const input = el("input", { value: call.name || "", ariaLabel: "Nom du contact", maxLength: 60 });
  let cancelled = false;
  input.onkeydown = (e) => {
    if (e.key === "Escape") cancelled = true;
    if (e.key === "Enter" || e.key === "Escape") input.blur();
  };
  input.onblur = () => { input.replaceWith(title); if (!cancelled) send({ t: "name", number: call.number, name: input.value }); };
  title.replaceWith(input);
  input.focus();
}

// ---------------------------------------------------------------- actions

async function dial() {
  const number = $("number").value.trim();
  if (!number) return $("number").focus();
  try { await openAudio(); } catch (e) { return fail(e.message); }
  send({ t: "dial", number });
}

async function take() {
  try { await openAudio(); } catch (e) { return fail(e.message); }
  if (state.call) send({ t: "take" }); else closeAudio();
}

function press(key) {
  if (state.call?.mine && state.call.phase === "active") send({ t: "digit", digit: key });
  else if (!state.call) $("number").value += key;
}

$("keys").append(..."123456789*0#".split("").map((k) => el("button", { textContent: k, onclick: () => press(k) })));
$("green").onclick = () => (state.call ? take() : dial());
$("red").onclick = () => send({ t: "hangup" });
$("mute").onclick = () => mute($("mute").getAttribute("aria-pressed") !== "true");
$("simulate").onclick = () => context().then(() => send({ t: "simulate" }));
$("number").onkeydown = (e) => { if (e.key === "Enter") dial(); };
$("arm").onclick = async () => {
  await context();
  await window.Notification?.requestPermission();
  $("arm").hidden = true;
  ringing(state.call?.phase === "ringing");
};
addEventListener("keydown", (e) => {
  if (state.call && e.target.tagName !== "INPUT" && /^[0-9*#]$/.test(e.key)) press(e.key);
});
render();
connect();
