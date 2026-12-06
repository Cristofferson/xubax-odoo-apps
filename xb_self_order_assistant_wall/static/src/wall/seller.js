/* XUBAX - the kiosk's virtual seller on the videowall: small, with subtitles and voice.
   Plain ES5: the wall player may run an old browser. */
(function () {
    "use strict";
    var cfg = {};
    try { cfg = JSON.parse(document.getElementById("cfg").textContent || "{}"); } catch (e) { cfg = {}; }
    if (!cfg.token) { return; }
    var base = "/xb-va/w/" + encodeURIComponent(cfg.token);
    var box, still, idle, talk, walker, nameEl, sub, lastSeq = -1, audio = null, current = null, walkTimer = null;
    var stillUrl = null, broken = {}, arriving = false;

    function el(tag, cls, parent) {
        var e = document.createElement(tag);
        if (cls) { e.className = cls; }
        if (parent) { parent.appendChild(e); }
        return e;
    }

    function build() {
        box = el("div", "", document.body);
        box.id = "xbva-pip";
        var media = el("div", "xbva-media", box);
        still = el("img", "xbva-still", media);
        idle = el("video", "", media);
        talk = el("video", "xbva-talk", media);
        walker = el("img", "xbva-walker", document.body);
        [idle, talk].forEach(function (v) {
            v.muted = true; v.loop = true; v.autoplay = true; v.setAttribute("playsinline", "");
            // a player that cannot play it: back to the picture
            v.onerror = function () { broken[v.getAttribute("data-src")] = true; showStill(); };
        });
        nameEl = el("div", "xbva-name", media);
        sub = el("div", "xbva-sub", box);
        place();
        window.addEventListener("resize", place);
    }

    /* Her corner: on a wall of three or more screens, the right side of the middle screen, the white
       space beside the piece (the QR and the hand photo are on the last screen). On a smaller wall,
       the top left corner: the QR is on the right and the name at the bottom. */
    function spot() {
        var h = window.innerHeight, w = window.innerWidth, panel = h * 16 / 9;
        var panels = Math.max(1, Math.round(w / panel)), width = Math.round(h * 0.42), gap = Math.round(h * 0.04);
        var left = panels >= 3 ? Math.round(panel * Math.ceil(panels / 2)) - width - gap : gap;
        return { left: left, top: Math.round(h * 0.07), width: width };
    }

    function place() {
        var s = spot();
        box.style.left = s.left + "px";
        box.style.top = s.top + "px";
        box.style.width = s.width + "px";
    }

    function showStill() {
        var noVideo = !idle.getAttribute("data-src") || broken[idle.getAttribute("data-src")];
        setSrc(still, noVideo ? stillUrl : null);
        if (noVideo) { idle.style.display = "none"; }
        if (broken[talk.getAttribute("data-src")]) { talk.style.display = "none"; }
    }

    /* Long sentences: smaller letters until they fit, never below a readable size. */
    function fit() {
        var h = window.innerHeight, size = 0.03;
        sub.style.fontSize = Math.round(h * size) + "px";
        while (sub.scrollHeight > sub.clientHeight + 2 && size > 0.021) {
            size -= 0.002;
            sub.style.fontSize = Math.round(h * size) + "px";
        }
    }

    function setSrc(node, url) {
        if (url && node.getAttribute("data-src") !== url) {
            node.setAttribute("data-src", url);
            node.src = url;
        }
        node.style.display = url ? "" : "none";
    }

    function speakingState(on) {
        if (on) { box.className += box.className.indexOf("talking") < 0 ? " talking" : ""; }
        else { box.className = box.className.replace(/\s*talking/g, ""); }
    }

    function render(state) {
        if (!box) { build(); }
        if (!state.on) {
            box.className = "";
            arriving = false;
            clearTimeout(walkTimer);
            walker.className = "xbva-walker";
            if (audio) { audio.pause(); audio = null; }
            lastSeq = -1;
            return;
        }
        // once: the state comes every 1.5 s and the walk takes longer
        if (!/(^|\s)on(\s|$)/.test(box.className) && !arriving) { arrive(state); }
        nameEl.textContent = state.name || "";
        stillUrl = state.full || state.face;
        setSrc(idle, state.idle_webm || state.idle);
        setSrc(talk, state.talk_webm || state.talk);
        showStill();
        if (state.seq !== lastSeq) {
            lastSeq = state.seq;
            sub.textContent = state.text || "";
            sub.style.display = state.text ? "" : "none";
            fit();
            if (state.audio && state.audio !== current) {
                current = state.audio;
                if (audio) { audio.pause(); }
                audio = new Audio(state.audio);
                audio.onplay = function () { speakingState(true); };
                audio.onended = audio.onpause = function () { speakingState(false); };
                var playing = audio.play();
                if (playing && playing.catch) { playing.catch(function () { speakingState(false); }); }
            }
        }
    }

    /* She walks in from the kiosk's side (the wall is to its right: she comes from the left; in
       front of it or behind it: from below), then settles in her corner. Without a walking picture
       she just appears. */
    function arrive(state) {
        var side = state.side === "left" || state.side === "right";
        // from the side, the walking picture; from the front or the back, the usual one
        var img = side ? state.walk : (state.full || state.face);
        if (!img) { box.className = "on"; return; }
        arriving = true;
        setSrc(walker, img);
        // the wall left of the kiosk: she comes from the wall's right; in front / behind: from below
        var from = { left: "from-right", right: "from-left mirror" }[state.side] || "from-below";
        var s = spot(), w = window.innerWidth;
        walker.style.left = walker.style.right = walker.style.bottom = "";
        walker.className = "xbva-walker " + from;
        // next frame, so the walk starts from off the screen and ends in her corner
        setTimeout(function () {
            walker.className += " go";
            if (from === "from-right") { walker.style.right = (w - s.left - s.width) + "px"; }
            else if (from === "from-left mirror") { walker.style.left = s.left + "px"; }
            else { walker.style.left = s.left + "px"; walker.style.bottom = "2vh"; }
        }, 50);
        clearTimeout(walkTimer);
        walkTimer = setTimeout(function () {
            walker.className = "xbva-walker";
            box.className = "on";
            arriving = false;
        }, 6200);
    }

    function poll() {
        var xhr = new XMLHttpRequest();
        xhr.open("POST", base + "/state");
        xhr.setRequestHeader("Content-Type", "application/json");
        xhr.onload = function () {
            try { render(JSON.parse(xhr.responseText).result || { on: false }); } catch (e) { /* keep last */ }
        };
        xhr.send(JSON.stringify({ jsonrpc: "2.0", method: "call", params: {} }));
    }

    setInterval(poll, 1500);
    poll();
})();
