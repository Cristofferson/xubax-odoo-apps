/**
 * XUBAX - Virtual seller on the customer's phone: the kiosk conversation continues here,
 * by voice (live, or listen-think-answer) or by writing, with the seller big and alive on top.
 * Plain module, no framework.
 */
import { XbLiveVoice } from "/xb_self_order_assistant/static/src/app/live.js";
import { XbTalkingFace } from "/xb_self_order_assistant/static/src/app/talk.js";

const boot = JSON.parse(document.getElementById("m-boot").textContent);
const T = boot.texts;
const $ = (id) => document.getElementById(id);
const base = `/xb-va/${boot.config_id}`;
let token = boot.token;
let live = null;
let busy = false;
let face = null;
let recorder = null;

async function call(route, params = {}) {
    const resp = await fetch(`${base}/${route}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", method: "call", params: { m: boot.m, token, ...params } }),
    });
    const data = await resp.json();
    if (data.error) {
        throw new Error(data.error.message || "error");
    }
    return data.result;
}

// One call after the other: in parallel they collide saving the same conversation.
let queue = Promise.resolve();
const serial = (fn) => {
    const run = queue.then(fn, fn);
    queue = run.catch(() => {});
    return run;
};

function push(who, text) {
    const el = document.createElement("div");
    el.className = `m-msg m-${who}`;
    el.textContent = text;
    $("m-list").appendChild(el);
    $("m-list").scrollTop = $("m-list").scrollHeight;
}

function status(text, cls = "") {
    $("m-status").textContent = text;
    $("m-face").className = `m-face ${cls}`;
    if (face) {
        face.setSpeaking(cls === "talking");
    }
}

function subtitle(text) {
    $("m-sub").textContent = text || "";
}

/** Plays one answer; the lips move meanwhile. */
function play(url) {
    return new Promise((resolve) => {
        const audio = new Audio(url);
        audio.onplay = () => status(T.speaking, "talking");
        audio.onended = audio.onerror = audio.onpause = () => {
            status(live ? T.listening : T.talk, live && !live.muted ? "listening" : "");
            resolve();
        };
        audio.play().catch(resolve);
    });
}

async function showCards(ids) {
    if (!ids || !ids.length) {
        return;
    }
    const { cards } = await serial(() => call("cards", { ids }));
    renderCards(cards);
}

function renderCards(cards) {
    const box = $("m-cards");
    box.innerHTML = "";
    for (const c of cards) {
        const a = document.createElement(c.url ? "a" : "div");
        a.className = "m-card";
        if (c.url) {
            a.href = c.url;
            a.target = "_blank";
        }
        const img = document.createElement("img");
        img.src = c.image;
        img.alt = c.name;
        img.loading = "lazy";
        const name = document.createElement("b");
        name.textContent = c.name;
        const price = document.createElement("span");
        price.textContent = c.price;
        a.append(img, name, price);
        box.appendChild(a);
    }
}

// ------------------------------------------------------------ live voice
async function startLive() {
    status(T.thinking);
    try {
        const res = await call("live");
        if (!res.ok) {
            throw new Error("no live");
        }
        token = res.token || token;
        live = new XbLiveVoice({
            onSpeaking: (on) => status(on ? T.speaking : T.listening, on ? "talking" : "listening"),
            onListening: (on) => {
                $("m-mic").classList.toggle("on", on);
                status(on ? T.listening : T.talk, on ? "listening" : "");
            },
            onCustomer: (text) => {
                if (XbLiveVoice.isEcho(text, res.vocab)) {
                    return;
                }
                push("customer", text);
                serial(() => call("live_log", { who: "customer", text }));
            },
            onSeller: (text) => {
                push("seller", text);
                subtitle(text);
                serial(() => call("live_log", { who: "seller", text }));
            },
            onTool: async (name, args) => {
                const res = await serial(() => call("tool", { name, args }));
                const ui = res.ui || {};
                if (ui.products && ui.products.length) {
                    showCards(ui.products);
                }
                return res.output;
            },
            onUsage: (usage) => serial(() => call("live_log", { usage })),
            onSentence: (text) => sayLater(text),
            onError: (error) => console.warn("live voice", error),
            onEnd: () => {
                live = null;
                $("m-mic").classList.remove("on");
                status(T.talk);
            },
        }, { textMode: boot.rt_voice === "tts" });
        await live.start(res);
    } catch {
        live = null;
        push("seller", T.no_mic);
        openTyping();
        status(T.talk);
    }
}

// Adjustable-accent voice: each sentence with the chosen voice, the microphone paused meanwhile.
const voiceQueue = [];
let playing = false;
async function voiceUrl(text) {
    const form = new FormData();
    form.append("m", boot.m);
    form.append("token", token);
    form.append("text", text);
    // A voice that takes too long is skipped: the conversation must not wait for it.
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), 18000);
    try {
        const resp = await fetch(`${base}/speak`, { method: "POST", body: form, signal: abort.signal });
        const blob = await resp.blob();
        return resp.ok && blob.size ? URL.createObjectURL(blob) : null;
    } catch {
        return null;
    } finally {
        clearTimeout(timer);
    }
}
function sayLater(text) {
    if (!boot.speak) {
        return;
    }
    voiceQueue.push(voiceUrl(text));
    if (!playing) {
        playQueue();
    }
}
async function playQueue() {
    playing = true;
    const wasMuted = live ? live.muted : false;
    while (voiceQueue.length) {
        // while the voice downloads the customer can still talk; it pauses only while she speaks
        const url = await voiceQueue.shift();
        if (url) {
            if (live && !live.muted) {
                live.mute(true);
            }
            await play(url);
        }
    }
    playing = false;
    if (live && !wasMuted) {
        live.mute(false);
    }
}

// ------------------------------------------------------------ step by step (written, spoken answer)
async function speak(text) {
    if (!boot.speak) {
        return;
    }
    const form = new FormData();
    form.append("m", boot.m);
    form.append("token", token);
    form.append("text", text);
    try {
        const resp = await fetch(`${base}/speak`, { method: "POST", body: form });
        const blob = await resp.blob();
        if (resp.ok && blob.size) {
            await play(URL.createObjectURL(blob));
        }
    } catch {
        // the answer is written anyway
    }
}

// Listen-think-answer: the customer taps, talks, taps again.
async function toggleRecording() {
    if (recorder) {
        recorder.stop();
        return;
    }
    let stream;
    try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
        push("seller", T.no_mic);
        openTyping();
        return;
    }
    const chunks = [];
    const started = Date.now();
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (ev) => ev.data.size && chunks.push(ev.data);
    recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const type = recorder.mimeType || "audio/webm";
        recorder = null;
        $("m-mic").classList.remove("on");
        status(T.thinking);
        const form = new FormData();
        form.append("m", boot.m);
        form.append("token", token);
        form.append("seconds", String((Date.now() - started) / 1000));
        form.append("audio", new Blob(chunks, { type }), type.includes("mp4") ? "voice.mp4" : "voice.webm");
        let text = "";
        try {
            const resp = await fetch(`${base}/listen`, { method: "POST", body: form });
            const data = await resp.json();
            token = data.token || token;
            text = data.text || "";
        } catch {
            text = "";
        }
        status(T.talk);
        if (text) {
            send(text);
        }
    };
    recorder.start();
    $("m-mic").classList.add("on");
    status(T.listening, "listening");
}

function openTyping() {
    $("m-type").classList.add("open");
    $("m-input").focus();
}

async function send(text) {
    text = (text || "").trim();
    if (!text || busy) {
        return;
    }
    $("m-input").value = "";
    push("customer", text);
    if (live) {
        serial(() => call("live_log", { who: "customer", text }));
        live.say(text);
        return;
    }
    busy = true;
    status(T.thinking);
    try {
        const res = await serial(() => call("chat", { text }));
        token = res.token || token;
        push("seller", res.reply);
        subtitle(res.reply);
        if (res.products && res.products.length) {
            renderCards(await (await serial(() => call("cards", { ids: res.products.map((p) => p.id) }))).cards);
        }
        busy = false;
        status(T.talk);
        await speak(res.reply);
    } catch {
        push("seller", T.error);
    } finally {
        busy = false;
    }
}

// ------------------------------------------------------------ start
const canTalk = () => boot.listen && navigator.mediaDevices && (boot.engine === "realtime" ? window.RTCPeerConnection : window.MediaRecorder);

/** The first tap (phones only let a page use the microphone and the speaker after one). */
async function begin() {
    $("m-start").classList.add("gone");
    if (!canTalk()) {
        openTyping();
        speak(T.welcome);
        return;
    }
    if (boot.engine === "realtime") {
        startLive();
    } else {
        subtitle(T.welcome);
        await speak(T.welcome);
        toggleRecording();
    }
}

async function init() {
    $("m-name").textContent = boot.name;
    $("m-input").placeholder = T.placeholder;
    $("m-send").textContent = T.send;
    $("m-start-text").textContent = canTalk() ? T.start : T.write;
    if (boot.avatar && boot.avatar.face) {
        $("m-face").src = `${base}/avatar/face?m=${boot.m}&unique=${encodeURIComponent(boot.avatar.stamp)}`;
    }
    if (boot.avatar && (boot.avatar.full || boot.avatar.face)) {
        const kind = boot.avatar.full ? "full" : "face";
        face = new XbTalkingFace($("m-canvas"), { mouth: kind === "full" && boot.avatar.mouth, posY: 0.15 });
        face.start();
        face.load(`${base}/avatar/${kind}?m=${boot.m}&unique=${encodeURIComponent(boot.avatar.stamp)}`);
    }
    status(T.talk);
    try {
        const history = await call("history");
        for (const msg of history.messages) {
            push(msg.who, msg.text);
        }
        renderCards(history.products);
    } catch {
        // a new conversation
    }
    push("system", T.welcome);
    $("m-start").addEventListener("click", begin);
    $("m-send").addEventListener("click", () => send($("m-input").value));
    $("m-input").addEventListener("keydown", (ev) => ev.key === "Enter" && send($("m-input").value));
    $("m-kbd").addEventListener("click", () => ($("m-type").classList.contains("open")
        ? $("m-type").classList.remove("open") : openTyping()));
    $("m-mic").addEventListener("click", () => {
        if (!$("m-start").classList.contains("gone")) {
            begin();
        } else if (!canTalk()) {
            openTyping();
        } else if (boot.engine !== "realtime") {
            toggleRecording();
        } else if (live) {
            live.mute(!live.muted);
        } else {
            startLive();
        }
    });
}

init();
