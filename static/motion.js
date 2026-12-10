/* Clipping Tool — interactive motion. Plain JavaScript, no libraries.
 *
 * Every effect borrows from what the tool does:
 *   - Headlines behave like the tool's captions: a yellow highlight moves word to word (follow it with your mouse).
 *   - The timeline on the clip page is a long video with the AI's picks in yellow; scrub it to preview a clip.
 *   - Scheduler figures flip into place like a departures board.
 *   - The tab underline follows your pointer; the main button leans toward it; finished clips tilt as you move over them.
 * Decoration only: if anything here fails, the page works the same. "Reduce motion" in the computer's settings is respected.
 */
(() => {
"use strict";
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const FINE = matchMedia("(pointer: fine)").matches;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const lerp = (a, b, t) => a + (b - a) * t;
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/* ───────── Caption headlines ───────── */
function captionHeadlines() {
  $$("main h1, .results-head h2").forEach(h => {
    if (!h.textContent.trim() || h.dataset.cap === h.textContent) return;  // already done (or empty for now)
    h.classList.add("cap-line");
    h.setAttribute("aria-label", h.textContent.trim().replace(/\s+/g, " "));
    const words = [];
    const walk = node => [...node.childNodes].forEach(n => {
      if (n.nodeType === 3) {
        const frag = document.createDocumentFragment();
        n.textContent.split(/(\s+)/).forEach(part => {
          if (!part) return;
          if (/^\s+$/.test(part)) { frag.append(part); return; }
          const w = document.createElement("span");
          w.className = "cap-word"; w.textContent = part; w.setAttribute("aria-hidden", "true");
          words.push(w); frag.append(w);
        });
        n.replaceWith(frag);
      } else if (n.nodeType === 1) walk(n);
    });
    walk(h);
    const box = document.createElement("span");
    box.className = "cap-box"; box.setAttribute("aria-hidden", "true");
    h.prepend(box);
    h.dataset.cap = h.textContent;

    let current = null;
    const show = (w, instant) => {
      if (current === w) return;
      current?.classList.remove("on");
      current = w;
      if (!w) { box.classList.remove("show"); return; }
      w.classList.add("on");
      const padX = Math.max(4, w.offsetHeight * .1), padY = w.offsetHeight * .02;
      if (instant || !box.classList.contains("show")) box.classList.add("snap");
      box.style.transform = `translate(${w.offsetLeft - padX}px, ${w.offsetTop + padY}px)`;
      box.style.width = `${w.offsetWidth + padX * 2}px`;
      box.style.height = `${w.offsetHeight - padY * 2}px`;
      box.offsetWidth;  // apply the jump before re-enabling the glide
      box.classList.remove("snap");
      box.classList.add("show");
    };

    // Read it out once, like a caption, then hand control to the pointer.
    let reading = !REDUCED;
    if (reading) {
      words.forEach((w, i) => setTimeout(() => { if (reading) show(w, i === 0); }, 350 + i * 300));
      setTimeout(() => { if (reading) { reading = false; show(null); } }, 350 + words.length * 300 + 500);
    }
    h.addEventListener("pointermove", e => {
      const w = e.target.closest?.(".cap-word");
      if (w) { reading = false; show(w); }
    });
    h.addEventListener("pointerleave", () => { if (!reading) show(null); });
    addEventListener("resize", () => { if (current) { const w = current; current = null; show(w, true); } });
  });
}

/* ───────── Timeline: a long video with the AI's picks, scrubbable ───────── */
const MOMENTS = [
  { a: .07, b: .125, words: ["No", "way", "he", "just", "did", "that"], score: 94 },
  { a: .29, b: .335, words: ["Wait", "for", "it"], score: 88 },
  { a: .5,  b: .545, words: ["This", "is", "the", "best", "part"], score: 91 },
  { a: .76, b: .81,  words: ["He", "got", "roasted", "so", "bad"], score: 86 },
];
function timeline() {
  const hero = document.querySelector(".hero");
  if (!hero) return;
  const N = 88;
  const el = document.createElement("div");
  el.className = "reel"; el.setAttribute("aria-hidden", "true");
  const bars = [];
  let barsHtml = "";
  for (let i = 0; i < N; i++) {
    const x = i / N;
    const m = MOMENTS.find(k => x >= k.a && x <= k.b);
    const h = clamp(.28 + .22 * Math.sin(i * .7) * Math.sin(i * .23 + 1) + .18 * Math.sin(i * 1.9 + 2) + (m ? .38 : 0), .12, 1);
    bars.push(h);
    barsHtml += `<i class="${m ? "hot" : ""}" style="--h:${h.toFixed(3)}"></i>`;
  }
  el.innerHTML = `
    <div class="reel-main">
      <div class="reel-top"><span>A 10-hour stream</span><span class="reel-tc">0:00:00</span></div>
      <div class="reel-track">
        <div class="reel-bars">${barsHtml}</div>
        ${MOMENTS.map((m, i) => `<b class="reel-mark" data-i="${i}" style="left:${m.a * 100}%;width:${(m.b - m.a) * 100}%"></b>`).join("")}
        <div class="reel-head"></div>
      </div>
      <div class="reel-foot">Move across the timeline. The yellow parts are the moments the AI keeps.</div>
    </div>
    <div class="reel-pop"><div class="phone"><div class="screen"></div><div class="idle">Waiting for a good bit</div><div class="cap"></div></div><div class="score">Score</div></div>`;
  hero.querySelector(".sub")?.after(el);

  const track = el.querySelector(".reel-track"), head = el.querySelector(".reel-head"), tc = el.querySelector(".reel-tc");
  const pop = el.querySelector(".reel-pop"), cap = el.querySelector(".cap"), score = el.querySelector(".score");
  const barEls = $$(".reel-bars i", el), marks = $$(".reel-mark", el);
  let pos = .02, target = .02, hovering = false, active = -1, wordIdx = 0, wordTimer = 0, last = performance.now();

  const fmt = p => { const s = Math.round(p * 36000); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
  const setWords = i => {
    cap.innerHTML = MOMENTS[i].words.map(w => `<span>${w}</span>`).join(" ");
    score.textContent = `Score ${MOMENTS[i].score}`;
    wordIdx = 0; wordTimer = 0; lightWord();
  };
  const lightWord = () => $$("span", cap).forEach((s, k) => s.classList.toggle("on", k === wordIdx));

  const frame = now => {
    const dt = Math.min(.05, (now - last) / 1000); last = now;
    if (!hovering && !REDUCED) target = (target + dt * .045) % 1;   // a slow, steady play-through when left alone
    const wrapped = Math.abs(target - pos) > .5;
    pos = wrapped ? target : lerp(pos, target, 1 - Math.exp(-dt * (hovering ? 14 : 6)));
    head.style.left = `${pos * 100}%`;
    tc.textContent = fmt(pos);
    const lit = Math.floor(pos * N);
    barEls.forEach((b, k) => b.classList.toggle("past", k <= lit));
    const i = MOMENTS.findIndex(m => pos >= m.a && pos <= m.b);
    if (i !== active) {
      marks.forEach((m, k) => m.classList.toggle("on", k === i));
      active = i;
      if (i >= 0) { setWords(i); pop.classList.add("show"); } else pop.classList.remove("show");
    }
    if (active >= 0) {
      if ((wordTimer += dt) > .28) { wordTimer = 0; wordIdx = (wordIdx + 1) % MOMENTS[active].words.length; lightWord(); }
    }
    requestAnimationFrame(frame);
  };
  const toPos = e => { const r = track.getBoundingClientRect(); return clamp((e.clientX - r.left) / r.width, 0, .999); };
  track.addEventListener("pointerenter", e => { hovering = true; target = toPos(e); });
  track.addEventListener("pointermove", e => { hovering = true; target = toPos(e); });
  track.addEventListener("pointerleave", () => { hovering = false; });
  track.addEventListener("pointerdown", e => {
    target = toPos(e);
    const m = MOMENTS.findIndex(k => target >= k.a && target <= k.b);
    if (m < 0) return;
    const mark = marks[m];
    mark.classList.remove("pop"); mark.offsetWidth; mark.classList.add("pop");
    pop.classList.remove("bump"); pop.offsetWidth; pop.classList.add("bump");
  });
  requestAnimationFrame(frame);
}

/* ───────── Departures-board figures ───────── */
function flipBoard() {
  const GLYPHS = "0123456789";
  const seen = new Map();
  const keyOf = el => (el.closest("[data-ch]")?.dataset.ch || el.closest("[id]")?.id || "") + "|" + (el.parentElement.querySelector(".k")?.textContent || "");
  const flip = (el, force) => {
    const text = el.textContent;
    const key = keyOf(el);
    if (!force && seen.get(key) === text) { seen.set(key, text); return; }
    seen.set(key, text);
    if (REDUCED) return;
    el.setAttribute("aria-label", text);
    el.innerHTML = [...text].map((c, i) => c === " " ? " " : `<span class="flap" style="--d:${i * 38}ms" data-c="${c.replace(/"/g, "&quot;")}">${c}</span>`).join("");
    $$(".flap", el).forEach((s, i) => {
      const final = s.dataset.c;
      if (!/[0-9A-Za-z]/.test(final)) return;
      const pool = /[0-9]/.test(final) ? GLYPHS : "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
      let n = 3 + (i % 3);
      const tick = () => {
        if (!s.isConnected) return;
        if (n-- <= 0) { s.textContent = final; return; }
        s.textContent = pool[Math.floor(Math.random() * pool.length)];
        if (/[a-z]/.test(final)) s.textContent = s.textContent.toLowerCase();
        setTimeout(tick, 55);
      };
      setTimeout(tick, i * 38);
    });
  };
  const scan = root => root.querySelectorAll?.(".stat .v").forEach(el => flip(el));
  scan(document);
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => {
    if (n.nodeType !== 1 || n.classList?.contains("flap")) return;
    if (n.matches(".stat .v")) flip(n); else scan(n);
  }))).observe(document.body, { childList: true, subtree: true });
  document.addEventListener("pointerover", e => {
    const st = e.target.closest?.(".stat");
    if (!st || st.contains(e.relatedTarget)) return;
    const v = st.querySelector(".v");
    if (v && !v.querySelector(".flap.busy")) flip(v, true);
  });
}

/* ───────── Tab underline that follows the pointer ───────── */
function tabInk() {
  const tabs = document.querySelector(".tabs");
  if (!tabs) return;
  const ink = document.createElement("span");
  ink.className = "tab-ink"; ink.setAttribute("aria-hidden", "true");
  tabs.appendChild(ink);
  tabs.classList.add("has-ink");
  const on = tabs.querySelector("a.on");
  const moveTo = (a, instant) => {
    if (!a) { ink.style.opacity = 0; return; }
    if (instant) ink.classList.add("snap");
    ink.style.opacity = 1;
    ink.style.transform = `translateX(${a.offsetLeft - 2}px)`;
    ink.style.width = `${a.offsetWidth + 4}px`;
    ink.offsetWidth; ink.classList.remove("snap");
  };
  moveTo(on, true);
  tabs.addEventListener("pointerover", e => { const a = e.target.closest("a"); if (a) moveTo(a); });
  tabs.addEventListener("pointerleave", () => moveTo(on));
  tabs.addEventListener("focusin", e => moveTo(e.target.closest("a")));
  tabs.addEventListener("focusout", () => moveTo(on));
  addEventListener("resize", () => moveTo(on, true));
  document.fonts?.ready.then(() => moveTo(on, true));
}

/* ───────── Main button leans toward the pointer ───────── */
function magnet() {
  if (!FINE || REDUCED) return;
  document.addEventListener("pointermove", e => {
    $$(".btn-lg").forEach(b => {
      const r = b.getBoundingClientRect();
      const dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
      const near = Math.abs(dx) < r.width / 2 + 40 && Math.abs(dy) < r.height / 2 + 40;
      b.style.transform = near && !b.disabled ? `translate(${dx * .035}px, ${dy * .18}px)` : "";
    });
  }, { passive: true });
}

/* ───────── Finished clips tilt as you move over them ───────── */
function tilt() {
  if (!FINE || REDUCED) return;
  let cur = null;
  document.addEventListener("pointermove", e => {
    const c = e.target.closest?.(".clip");
    if (cur && cur !== c) { cur.style.transform = ""; cur.classList.remove("tilting"); }
    cur = c;
    if (!c) return;
    const r = c.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - .5, y = (e.clientY - r.top) / r.height - .5;
    c.classList.add("tilting");
    c.style.transform = `perspective(900px) rotateX(${(-y * 5).toFixed(2)}deg) rotateY(${(x * 7).toFixed(2)}deg) translateY(-4px)`;
  }, { passive: true });
}

const start = () => {
  document.documentElement.classList.add("motion");
  captionHeadlines(); timeline(); flipBoard(); tabInk(); magnet(); tilt();
  // Result titles are added after a job finishes: give them the caption treatment too.
  new MutationObserver(() => captionHeadlines()).observe(document.querySelector("main") || document.body, { childList: true, subtree: true, characterData: true });
};
const go = () => (document.fonts?.ready || Promise.resolve()).then(start);
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go); else go();
})();
