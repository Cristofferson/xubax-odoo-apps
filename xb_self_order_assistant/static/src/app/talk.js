/**
 * XUBAX - A still picture that looks alive, for sellers without videos: it breathes, sways a
 * little and, while it speaks, its jaw opens and closes like syllables (the part of the picture
 * under the lips is stretched down a few pixels, with soft edges).
 * Plain module, no framework: the kiosk and the customer's phone both use it.
 */
export class XbTalkingFace {
    /**
     * @param {HTMLCanvasElement} canvas drawn like ``object-fit: cover; object-position: 50% <posY>``
     * @param {object} options mouth: [x, y, width, chin] in % of the picture (or false), posY: 0..1
     */
    constructor(canvas, { mouth = false, posY = 0.2 } = {}) {
        this.canvas = canvas;
        this.ctx = canvas.getContext("2d");
        this.mouth = mouth;
        this.posY = posY;
        this.img = null;
        this.speaking = false;
        this.open = 0;
        this.target = 0;
        this.nextSyllable = 0;
        this.patch = document.createElement("canvas");
        this.frame = this.frame.bind(this);
        this.raf = null;
        this.last = 0;
    }

    load(url) {
        return new Promise((resolve) => {
            const img = new Image();
            img.onload = () => {
                this.img = img;
                resolve(true);
            };
            img.onerror = () => resolve(false);
            img.src = url;
        });
    }

    start() {
        if (!this.raf) {
            this.raf = requestAnimationFrame(this.frame);
        }
    }

    stop() {
        cancelAnimationFrame(this.raf);
        this.raf = null;
    }

    setSpeaking(on) {
        this.speaking = Boolean(on);
    }

    frame(now) {
        this.raf = requestAnimationFrame(this.frame);
        // ~30 frames a second is plenty and spares the kiosk.
        if (now - this.last < 32 || !this.img) {
            return;
        }
        this.last = now;
        this.draw(now / 1000);
    }

    /** Next jaw position: syllables while speaking (open, close, sometimes a short pause). */
    syllable(t) {
        if (!this.speaking) {
            this.target = 0;
        } else if (t >= this.nextSyllable) {
            const pause = Math.random() < 0.12;
            this.target = pause ? 0 : 0.35 + Math.random() * 0.65;
            this.nextSyllable = t + (pause ? 0.18 : 0.09 + Math.random() * 0.1);
        }
        this.open += (this.target - this.open) * 0.45;
        // after each syllable the mouth goes back towards closed
        this.target *= 0.6;
    }

    draw(t) {
        const { canvas, ctx, img } = this;
        const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
        const cw = Math.round(canvas.clientWidth * ratio);
        const ch = Math.round(canvas.clientHeight * ratio);
        if (!cw || !ch) {
            return;
        }
        if (canvas.width !== cw || canvas.height !== ch) {
            canvas.width = cw;
            canvas.height = ch;
        }
        const iw = img.naturalWidth;
        const ih = img.naturalHeight;
        const scale = Math.max(cw / iw, ch / ih);
        const dx = (cw - iw * scale) * 0.5;
        const dy = (ch - ih * scale) * this.posY;
        // Breathing (the body rises a little) and a slow sway of the whole person.
        const breath = Math.sin((t * 2 * Math.PI) / 4.6);
        const sway = Math.sin((t * 2 * Math.PI) / 7.3);
        const grow = 1 + 0.012 * (breath + 1);
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, cw, ch);
        ctx.translate(cw / 2, ch);
        ctx.rotate(sway * 0.004);
        ctx.scale(grow, grow);
        ctx.translate(-cw / 2, -ch - breath * ch * 0.002);
        ctx.translate(dx, dy);
        ctx.scale(scale, scale);
        ctx.drawImage(img, 0, 0);
        if (this.mouth) {
            this.syllable(t);
            if (this.open > 0.02) {
                this.drawJaw(iw, ih);
            }
        }
    }

    drawJaw(iw, ih) {
        const [mx, my, mw, chin] = this.mouth.map((v) => v / 100);
        const w = mw * iw * 1.5;
        const x0 = mx * iw - w / 2;
        const y0 = my * ih;
        const h = (chin - my) * ih * 1.35;
        const drop = this.open * (chin - my) * ih * 0.18;
        const p = this.patch;
        p.width = Math.ceil(w);
        p.height = Math.ceil(h + drop);
        const pc = p.getContext("2d");
        // the mouth opening, dark and soft, between the upper lip and the lower one
        const rx = mw * iw * 0.38;
        pc.save();
        pc.translate(w / 2, drop * 0.5);
        pc.scale(1, Math.max(drop * 0.75, 0.5) / rx);
        const dark = pc.createRadialGradient(0, 0, 0, 0, 0, rx);
        dark.addColorStop(0, "rgba(58, 22, 24, 0.95)");
        dark.addColorStop(0.75, "rgba(92, 40, 40, 0.75)");
        dark.addColorStop(1, "rgba(150, 80, 75, 0)");
        pc.fillStyle = dark;
        pc.beginPath();
        pc.arc(0, 0, rx, 0, 2 * Math.PI);
        pc.fill();
        pc.restore();
        // the lower lip, the chin and below go down: the jaw drops
        pc.drawImage(this.img, x0, y0, w, h, 0, drop, w, h);
        // soft edges so the patch melts into the picture
        pc.globalCompositeOperation = "destination-in";
        pc.save();
        pc.translate(w / 2, 0);
        pc.scale(1, (h + drop) / (w / 2));
        const mask = pc.createRadialGradient(0, 0, 0, 0, 0, w / 2);
        mask.addColorStop(0, "rgba(0,0,0,1)");
        mask.addColorStop(0.6, "rgba(0,0,0,1)");
        mask.addColorStop(1, "rgba(0,0,0,0)");
        pc.fillStyle = mask;
        pc.fillRect(-w / 2, 0, w, w / 2);
        pc.restore();
        pc.globalCompositeOperation = "source-over";
        this.ctx.drawImage(p, x0, y0);
    }
}
