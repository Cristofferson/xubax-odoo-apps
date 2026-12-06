/**
 * XUBAX - Virtual seller, live voice: the kiosk talks directly with the live voice model
 * (WebRTC). Odoo gives a short-lived key, and does what the model asks (search products,
 * show them, call a person...).
 */
const CALLS_URL = "https://api.openai.com/v1/realtime/calls";

// While she talks, her own voice comes back through the microphone (speaker -> mic) and the live
// model takes it as the customer interrupting her. So while she talks the microphone is held, and
// it opens only when it hears clearly more than her echo: a person talking over her.
const GATE_EVERY_MS = 50;
const GATE_OVER_ECHO = 2; // the person must sound this many times louder than her echo
const GATE_MIN_LEVEL = 0.015; // and at least this loud (quiet room noise never opens it)
const GATE_SAMPLES = 4; // for this many samples in a row (200 ms)
const GATE_TAIL_MS = 400; // her voice still sounds a moment after she stops

function level(analyser, buf) {
    analyser.getFloatTimeDomainData(buf);
    let sum = 0;
    for (const x of buf) {
        sum += x * x;
    }
    return Math.sqrt(sum / buf.length);
}

export class XbLiveVoice {
    /**
     * @param {Object} hooks
     *   onSpeaking(bool), onListening(bool), onCustomer(text), onSeller(text),
     *   onTool(name, args) -> Promise<string>, onUsage(usage), onError(error), onEnd()
     */
    constructor(hooks, { textMode = false } = {}) {
        this.hooks = hooks;
        // Text mode: the model answers in text, said by another voice (hooks.onSentence).
        this.textMode = textMode;
        this.pending = "";
        this.pc = null;
        this.dc = null;
        this.stream = null;
        this.audio = null;
        this.muted = false;
        this.gate = null;
    }

    get active() {
        return Boolean(this.pc);
    }

    async start({ key, model }) {
        this.stream = await navigator.mediaDevices.getUserMedia({
            audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
        const pc = new RTCPeerConnection();
        this.pc = pc;
        this.audio = new Audio();
        this.audio.autoplay = true;
        pc.ontrack = (ev) => {
            this.audio.srcObject = ev.streams[0];
            this.gateSetup(ev.streams[0]);
        };
        pc.onconnectionstatechange = () => {
            if (["failed", "closed", "disconnected"].includes(pc.connectionState)) {
                this.stop();
            }
        };
        for (const track of this.stream.getTracks()) {
            pc.addTrack(track, this.stream);
        }
        const dc = pc.createDataChannel("oai-events");
        this.dc = dc;
        dc.onmessage = (ev) => this.onEvent(JSON.parse(ev.data));
        const opened = new Promise((resolve) => (dc.onopen = resolve));
        const offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        const resp = await fetch(`${CALLS_URL}?model=${encodeURIComponent(model)}`, {
            method: "POST",
            body: offer.sdp,
            headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/sdp" },
        });
        if (!resp.ok) {
            this.stop();
            throw new Error(`Live voice refused (${resp.status})`);
        }
        await pc.setRemoteDescription({ type: "answer", sdp: await resp.text() });
        await opened;
        this.hooks.onListening(true);
        // The seller greets first.
        this.send({ type: "response.create" });
    }

    send(event) {
        if (this.dc && this.dc.readyState === "open") {
            this.dc.send(JSON.stringify(event));
        }
    }

    /** A typed message, as if the customer had said it. */
    /**
     * True when what the transcription "heard" is only an echo of the shop's word list
     * (it happens on silence or noise): it is not shown nor saved.
     */
    static isEcho(text, vocab) {
        const norm = (s) => (s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
        const said = norm(text);
        if (!said || !vocab) {
            return false;
        }
        return norm(vocab).includes(said) && (said.length > 25 || (said.match(/,/g) || []).length >= 2);
    }

    say(text) {
        this.send({
            type: "conversation.item.create",
            item: { type: "message", role: "user", content: [{ type: "input_text", text }] },
        });
        this.send({ type: "response.create" });
    }

    /** Pauses the microphone (the seller keeps talking). */
    mute(muted) {
        this.muted = muted;
        this.sendMic(!muted && !(this.gate && this.gate.held));
        this.hooks.onListening(!muted);
    }

    sendMic(on) {
        for (const track of this.stream ? this.stream.getAudioTracks() : []) {
            track.enabled = on;
        }
    }

    /** Listens to the microphone and to her voice, apart from what goes to the model. */
    gateSetup(voice) {
        if (this.textMode || this.gate || !this.stream) {
            return;
        }
        try {
            const ctx = new AudioContext();
            const tap = (stream) => {
                const analyser = ctx.createAnalyser();
                analyser.fftSize = 1024;
                ctx.createMediaStreamSource(stream).connect(analyser);
                return analyser;
            };
            this.gate = {
                ctx,
                mic: tap(this.stream.clone()),
                voice: tap(voice),
                buf: new Float32Array(1024),
                held: false,
                timer: null,
                tail: null,
            };
            ctx.resume();
        } catch {
            this.gate = null; // without it she listens as before
        }
    }

    /** She starts talking: hold the microphone; open it if someone talks over her. */
    gateHold() {
        const g = this.gate;
        if (!g || g.ctx.state !== "running") {
            return;
        }
        clearTimeout(g.tail);
        if (g.held) {
            return;
        }
        g.held = true;
        this.sendMic(false);
        let echo = 1; // mic level per voice level: starts high and learns the real echo
        let voiceEnv = 0;
        let over = 0;
        g.timer = setInterval(() => {
            const mic = level(g.mic, g.buf);
            voiceEnv = Math.max(level(g.voice, g.buf), voiceEnv * 0.85);
            if (mic > Math.max(GATE_MIN_LEVEL, voiceEnv * echo * GATE_OVER_ECHO)) {
                if (++over >= GATE_SAMPLES) {
                    this.gateOpen(); // a person: let it through, the model stops her
                }
                return;
            }
            over = 0;
            if (voiceEnv > 0.01) {
                echo = Math.max(mic / voiceEnv, echo * 0.97);
            }
        }, GATE_EVERY_MS);
    }

    gateOpen() {
        const g = this.gate;
        if (!g || !g.held) {
            return;
        }
        clearInterval(g.timer);
        clearTimeout(g.tail);
        g.held = false;
        this.sendMic(!this.muted);
    }

    async onEvent(ev) {
        const h = this.hooks;
        switch (ev.type) {
            case "input_audio_buffer.speech_started":
            case "response.created":
                if (h.onActivity) {
                    h.onActivity();
                }
                break;
            case "output_audio_buffer.started":
                this.gateHold();
                h.onSpeaking(true);
                break;
            case "output_audio_buffer.stopped":
            case "output_audio_buffer.cleared":
                if (this.gate) {
                    clearTimeout(this.gate.tail);
                    this.gate.tail = setTimeout(() => this.gateOpen(), GATE_TAIL_MS);
                }
                h.onSpeaking(false);
                break;
            case "conversation.item.input_audio_transcription.completed":
                if (ev.transcript && ev.transcript.trim()) {
                    h.onCustomer(ev.transcript.trim());
                }
                break;
            case "response.output_text.delta":
                if (this.textMode) {
                    this.pending += ev.delta || "";
                    // Whole sentences go out at once, so the voice starts before the answer ends.
                    let match;
                    while ((match = this.pending.match(/^([\s\S]*?[.!?…:;])\s+/))) {
                        this.pending = this.pending.slice(match[0].length);
                        if (match[1].trim()) {
                            h.onSentence(match[1].trim());
                        }
                    }
                }
                break;
            case "response.output_text.done":
                if (this.textMode) {
                    if (this.pending.trim()) {
                        h.onSentence(this.pending.trim());
                    }
                    this.pending = "";
                    if (ev.text && ev.text.trim()) {
                        h.onSeller(ev.text.trim());
                    }
                }
                break;
            case "response.output_audio_transcript.done":
                if (ev.transcript && ev.transcript.trim()) {
                    h.onSeller(ev.transcript.trim());
                }
                break;
            case "response.function_call_arguments.done": {
                let args = {};
                try {
                    args = JSON.parse(ev.arguments || "{}");
                } catch {
                    args = {};
                }
                let output;
                try {
                    output = await h.onTool(ev.name, args);
                } catch {
                    output = "Error al hacerlo.";
                }
                this.send({
                    type: "conversation.item.create",
                    item: { type: "function_call_output", call_id: ev.call_id, output: String(output) },
                });
                this.send({ type: "response.create" });
                break;
            }
            case "response.done":
                if (ev.response && ev.response.usage) {
                    h.onUsage(ev.response.usage);
                }
                break;
            case "error":
                h.onError(ev.error);
                break;
        }
    }

    stop() {
        const wasActive = this.active;
        if (this.gate) {
            clearInterval(this.gate.timer);
            clearTimeout(this.gate.tail);
            this.gate.ctx.close();
            this.gate = null;
        }
        if (this.dc) {
            this.dc.close();
        }
        if (this.pc) {
            this.pc.close();
        }
        for (const track of this.stream ? this.stream.getTracks() : []) {
            track.stop();
        }
        if (this.audio) {
            this.audio.srcObject = null;
        }
        this.pc = this.dc = this.stream = this.audio = null;
        if (wasActive) {
            this.hooks.onSpeaking(false);
            this.hooks.onListening(false);
            this.hooks.onEnd();
        }
    }
}
