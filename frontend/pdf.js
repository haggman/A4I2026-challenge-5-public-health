/* Printable PDFs for a finished plan: one flyer per stop (English page, then Spanish), and a
 * one-page overview of all stops for the outreach lead.
 *
 * The agents leave the calendar open: the communicator writes ONE flyer for all stops with
 * [date] and [time] placeholders, and the site scout picks a parking spot per tract. Here each
 * stop gets the next Saturday in turn (stop 1 = the coming Saturday), 9 AM to 5 PM, and its own
 * flyer: the communicator's text without its multi-stop "Where" list, plus this stop's date,
 * time, place and address.
 *
 * Plain functions over plain data, so it runs in the browser (window.HVP_PDF) and in Node for
 * tests. The jsPDF constructor is passed in; app.js loads jsPDF from cdnjs on first use.
 */
(function (root) {
  "use strict";

  const HOURS = { start: 9, end: 17 };

  // ------------------------------------------------------------------ parsing agent output

  /** The communicator's flyer, split into its English and Spanish sections (raw text). */
  function splitFlyer(text) {
    const s = String(text || "");
    const iEn = s.search(/FLYER\s*\(\s*English\s*\)/i);
    const iEs = s.search(/FLYER\s*\(\s*Espa(?:ñ|n)ol\s*\)/i);
    if (iEn < 0 && iEs < 0) return { en: s.trim() || null, es: null };
    const cut = (a, b) => (a < 0 ? null : s.slice(a, b > a ? b : undefined).replace(/^[^\n]*\n?/, "").trim() || null);
    return { en: cut(iEn, iEs), es: cut(iEs, iEn) };
  }

  const PLACEHOLDER = /\[(?:date|time|fecha|hora|day|d[ií]a|place|lugar|location|ubicaci[oó]n|parking[^\]]*|address|direcci[oó]n|number|n[uú]mero|phone|tel[eé]fono)[^\]]*\]/i;
  const plain = (l) => l.replace(/^\s*#+\s*/, "").replace(/\*\*|__|`/g, "")
    .replace(/(^|\s)[*_]([^*_\s][^*_]*?)[*_](?=\s|[.,;:!?]|$)/g, "$1$2").trim();
  const isItem = (l) => /^\s*(?:[-*•]|\d+[.)])\s+/.test(l);
  const isWhereHead = (l) => {
    const p = plain(l).replace(/^[-*•]\s*/, "");
    return p.length < 40 && /^(?:where|when|d[oó]nde|cu[aá]ndo|lugar|ubicaci[oó]n|location|fecha y lugar)\b/i.test(p);
  };

  /**
   * One language's flyer text -> { headline, blocks: [{t: "h"|"li"|"p", x}] }, without the
   * multi-stop "Where" list, any line naming a stop's place or address, and any line with a
   * [placeholder] left in it. `known` holds the place names and addresses to drop.
   */
  function parseFlyer(raw, known) {
    if (!raw) return null;
    known = (known || []).filter((k) => k && k.length > 4);
    const mentionsPlace = (l) => known.some((k) => l.includes(k));
    const lines = String(raw).split(/\r?\n/);
    const kept = [];
    for (let i = 0; i < lines.length; i++) {
      const l = lines[i];
      if (isWhereHead(l)) {
        let j = i + 1;
        while (j < lines.length) {
          const m = lines[j];
          if (!m.trim() || isItem(m) || /^\s{2,}\S/.test(m) || PLACEHOLDER.test(m) || mentionsPlace(m)) j++;
          else break;
        }
        i = j - 1;
        continue;
      }
      if (PLACEHOLDER.test(l) || mentionsPlace(l)) continue;
      if (l.trim() && !/[\p{L}\p{N}]/u.test(l)) continue; // a stray "*" or "---"
      kept.push(l);
    }
    const blocks = [];
    let para = [];
    const flush = () => { if (para.length) { blocks.push({ t: "p", x: para.join(" ") }); para = []; } };
    for (const l of kept) {
      if (!l.trim()) { flush(); continue; }
      const t = l.trim();
      const h = t.match(/^(?:#+\s*)?(?:\*\*|__)([^*_]+?)(?:\*\*|__)\s*:?\s*$/) || t.match(/^#+\s+(.+)$/);
      if (h && !isItem(l)) { flush(); blocks.push({ t: "h", x: h[1].trim().replace(/:$/, "") }); continue; }
      if (isItem(l)) { flush(); blocks.push({ t: "li", x: plain(l.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, "")) }); continue; }
      para.push(plain(l));
    }
    flush();
    let headline = null;
    if (blocks.length && blocks[0].t === "h") headline = blocks.shift().x;
    // A heading with nothing under it (its items were all stop details) is dropped.
    const real = blocks.filter((b) => /[\p{L}\p{N}]/u.test(b.x));
    const out = real.filter((b, i) => !(b.t === "h" && (!real[i + 1] || real[i + 1].t === "h")));
    return out.length ? { headline, blocks: out } : (headline ? { headline, blocks: [] } : null);
  }

  /** "<name>, <street>, <city>..." -> { name, address }; the address starts at the first part with a number. */
  function splitPlace(s) {
    s = String(s || "").trim().replace(/\.\s*$/, "");
    if (!s || /^(?:none|n\/a|no )/i.test(s)) return null;
    const parts = s.split(/,\s*/);
    let k = parts.findIndex((p, i) => i > 0 && /^\d/.test(p));
    if (k < 0) k = 1;
    const name = parts.slice(0, k).join(", ").trim();
    const address = parts.slice(k).join(", ").replace(/,\s*(?:USA|United States|EE\.?\s*UU\.?)\s*$/i, "").trim();
    return name ? { name, address: /^n\/a$/i.test(address) ? "" : address } : null;
  }

  /** The site scout's WHERE TO PARK lines -> { geo_id: { main, backup, details, why } }. */
  function parseSites(text) {
    const out = {};
    for (const line of String(text || "").split(/\r?\n/)) {
      const m = line.match(/^\s*[-*]?\s*\**\s*(\d{11})\s*\**\s*:\s*(.+)$/);
      if (!m) continue;
      let rest = m[2], why = "", bk = "", details = "";
      const wi = rest.search(/\s+Why:\s*/);
      if (wi >= 0) { why = rest.slice(wi).replace(/^\s+Why:\s*/, "").trim(); rest = rest.slice(0, wi); }
      const bi = rest.search(/\s*Backup:\s*/);
      if (bi >= 0) { bk = rest.slice(bi).replace(/^\s*Backup:\s*/, "").trim(); rest = rest.slice(0, bi); }
      const dm = rest.match(/\s*\(([^()]*)\)\s*\.?\s*$/);
      if (dm) { details = dm[1].trim(); rest = rest.slice(0, dm.index); }
      const main = splitPlace(rest);
      out[m[1]] = { main, backup: splitPlace(bk), kind: main ? (details.split(";")[0] || "").trim() : "", why };
    }
    return out;
  }

  // ------------------------------------------------------------------ dates

  /** The next n Saturdays after `from` (today by default; a Saturday today counts from next week). */
  function nextSaturdays(n, from) {
    const d = new Date(from || Date.now());
    d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() + ((6 - d.getDay() + 7) % 7 || 7));
    return Array.from({ length: n }, (_, i) => { const x = new Date(d); x.setDate(d.getDate() + 7 * i); return x; });
  }

  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const thisYear = () => new Date().getFullYear();
  function longDate(d, lang) {
    const y = d.getFullYear() !== thisYear();
    if (lang === "es") {
      return cap(d.toLocaleDateString("es-US", { weekday: "long", day: "numeric", month: "long" })) + (y ? ` de ${d.getFullYear()}` : "");
    }
    return d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }) + (y ? `, ${d.getFullYear()}` : "");
  }
  const shortDate = (d) => d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
  const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const hour = (h, lang) => (lang === "es" ? `${h % 12 || 12} ${h < 12 ? "a.m." : "p.m."}` : `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`);
  const hours = (lang) => `${hour(HOURS.start, lang)} – ${hour(HOURS.end, lang)}`;

  // ------------------------------------------------------------------ drawing helpers

  const C = {
    teal: [15, 118, 110], tealDark: [17, 94, 89], tealSoft: [240, 253, 250], tealLine: [153, 246, 228],
    mint: [204, 251, 241], ink: [17, 24, 39], ink2: [55, 65, 81], gray: [107, 114, 128],
    line: [229, 231, 235], paper: [248, 250, 252], stop: [234, 88, 12], white: [255, 255, 255],
    other: [156, 163, 175], safety: [13, 148, 136],
  };
  // The standard PDF fonts only cover Windows-1252; drop anything else (emoji, arrows, check marks).
  const CP1252 = "€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ";
  const clean = (s) => String(s == null ? "" : s)
    .replace(/[‐-‒−]/g, "-").replace(/[   ]/g, " ")
    .replace(/[^\x00-\xff]/gu, (ch) => (CP1252.includes(ch) ? ch : "")).replace(/\s{2,}/g, " ").trim();

  const font = (doc, size, style) => { doc.setFont("helvetica", style || "normal"); doc.setFontSize(size); };
  const ink = (doc, c) => doc.setTextColor(c[0], c[1], c[2]);
  const fill = (doc, c) => doc.setFillColor(c[0], c[1], c[2]);
  const stroke = (doc, c) => doc.setDrawColor(c[0], c[1], c[2]);
  const wrap = (doc, text, w, size, style) => { font(doc, size, style); return doc.splitTextToSize(clean(text), w); };
  const lines = (doc, L, x, y, lh, opts) => L.forEach((l, i) => doc.text(l, x, y + i * lh, opts));

  // Blocks of flyer text; returns the height used. draw=false only measures.
  function drawBlocks(doc, blocks, x, y0, w, fs, draw) {
    let y = y0;
    const lh = fs * 1.42;
    blocks.forEach((b, i) => {
      if (b.t === "h") {
        if (i) y += fs * 0.7;
        const L = wrap(doc, b.x, w, fs + 1, "bold");
        if (draw) { ink(doc, C.tealDark); lines(doc, L, x, y + fs, lh); }
        y += L.length * lh + fs * 0.25;
      } else if (b.t === "li") {
        const L = wrap(doc, b.x, w - 18, fs, "normal");
        if (draw) { fill(doc, C.teal); doc.circle(x + 5, y + fs * 0.66, fs * 0.2, "F"); ink(doc, C.ink2); lines(doc, L, x + 18, y + fs, lh); }
        y += L.length * lh + fs * 0.15;
      } else {
        if (i && blocks[i - 1].t === "li") y += fs * 0.6;
        const L = wrap(doc, b.x, w, fs, "normal");
        if (draw) { ink(doc, C.ink2); lines(doc, L, x, y + fs, lh); }
        y += L.length * lh + fs * 0.55;
      }
    });
    return y - y0;
  }

  // ------------------------------------------------------------------ flyer

  const T = {
    en: {
      kicker: "FREE   ·   NO INSURANCE NEEDED   ·   NO APPOINTMENT",
      headline: "Free health check-ups in your neighborhood",
      body: [
        { t: "p", x: "A nurse will check your blood pressure and blood sugar, for free." },
        { t: "li", x: "Free" }, { t: "li", x: "No insurance needed" }, { t: "li", x: "No appointment needed: just walk up" },
      ],
      when: "WHEN & WHERE", tba: "Place to be announced", near: (x) => `Near ${x}`,
      stop: (n, m) => `Stop ${n} of ${m}`, footer: (c) => `Mobile health van  ·  ${c}`,
      artCredit: "  ·  Illustration: AI-generated",
    },
    es: {
      kicker: "GRATIS   ·   NO NECESITA SEGURO   ·   SIN CITA",
      headline: "Chequeos de salud gratis en su vecindario",
      body: [
        { t: "p", x: "Una enfermera le revisará la presión arterial y el azúcar en la sangre, gratis." },
        { t: "li", x: "Gratis" }, { t: "li", x: "No necesita seguro médico" }, { t: "li", x: "No necesita cita: solo venga" },
      ],
      when: "CUÁNDO Y DÓNDE", tba: "Lugar por anunciar", near: (x) => `Cerca de ${x}`,
      stop: (n, m) => `Parada ${n} de ${m}`, footer: (c) => `Van de salud móvil  ·  ${c}`,
      artCredit: "  ·  Ilustración: generada por IA",
    },
  };

  const PAGE = { w: 612, h: 792 }; // US Letter, points

  function flyerPage(doc, lang, s) {
    const t = T[lang], M = 50, CW = PAGE.w - 2 * M;
    const text = s.text && (s.text.blocks.length || s.text.headline) ? s.text : null;
    const headline = (text && text.headline) || t.headline;
    const blocks = text && text.blocks.length ? text.blocks : t.body;

    // Band: who it's for, and the headline. With an illustration (Gemini image model, no text in it),
    // the picture fills the band and a translucent teal panel on its left carries the headline; every
    // word is still printed here, never drawn by the model.
    let bandH;
    if (s.art && s.art.dataUrl) {
      const artH = Math.round(PAGE.w * (s.art.h || 9) / (s.art.w || 21));
      const panelW = Math.round(PAGE.w * 0.5);
      const hlA = wrap(doc, headline, panelW - M - 16, 26, "bold");
      bandH = Math.max(artH, 96 + hlA.length * 30 + 24);
      fill(doc, C.teal); doc.rect(0, 0, PAGE.w, bandH, "F");
      doc.addImage(s.art.dataUrl, s.art.format || "JPEG", 0, bandH - artH, PAGE.w, artH, s.art.alias, "FAST");
      if (doc.GState) doc.setGState(new doc.GState({ opacity: 0.86 }));
      fill(doc, C.teal); doc.rect(0, 0, panelW, bandH, "F");
      if (doc.GState) doc.setGState(new doc.GState({ opacity: 1 }));
      font(doc, 8.5, "bold"); ink(doc, C.mint);
      lines(doc, wrap(doc, t.kicker, panelW - M - 16, 8.5, "bold"), M, 56, 12);
      font(doc, 26, "bold"); ink(doc, C.white); lines(doc, hlA, M, 100, 30);
    } else {
      const hl = wrap(doc, headline, CW, 30, "bold");
      bandH = Math.max(160, 104 + (hl.length - 1) * 35 + 42);
      fill(doc, C.teal); doc.rect(0, 0, PAGE.w, bandH, "F");
      font(doc, 10, "bold"); ink(doc, C.mint); doc.text(clean(t.kicker), M, 58);
      font(doc, 30, "bold"); ink(doc, C.white); lines(doc, hl, M, 104, 35);
    }

    // When & where card, with a calendar tile.
    const top = bandH + 28, tileW = 96, x2 = M + 22 + tileW + 24, w2 = PAGE.w - M - 22 - x2;
    const place = s.site ? s.site.name : t.tba;
    const addr = s.site ? s.site.address : (s.near ? t.near(s.near) : "");
    const dL = wrap(doc, longDate(s.date, lang), w2, 21, "bold");
    const pL = wrap(doc, place, w2, 15, "bold");
    const aL = addr ? wrap(doc, addr, w2, 12, "normal") : [];
    const innerH = 30 + dL.length * 25 + 24 + 14 + pL.length * 19 + aL.length * 16;
    const cardH = Math.max(152, innerH + 22);
    fill(doc, C.tealSoft); stroke(doc, C.tealLine); doc.setLineWidth(1);
    doc.roundedRect(M, top, CW, cardH, 12, 12, "FD");

    const tx = M + 22, ty = top + (cardH - 112) / 2;
    fill(doc, C.teal); doc.roundedRect(tx, ty, tileW, 112, 9, 9, "F");
    fill(doc, C.white); doc.roundedRect(tx + 2, ty + 28, tileW - 4, 82, 7, 7, "F");
    const wk = s.date.toLocaleDateString(lang === "es" ? "es-US" : "en-US", { weekday: "short" }).replace(/\.$/, "").toUpperCase();
    const mo = s.date.toLocaleDateString(lang === "es" ? "es-US" : "en-US", { month: "short" }).replace(/\.$/, "").toUpperCase();
    font(doc, 12, "bold"); ink(doc, C.white); doc.text(clean(wk), tx + tileW / 2, ty + 19, { align: "center" });
    font(doc, 13, "bold"); ink(doc, C.teal); doc.text(clean(mo), tx + tileW / 2, ty + 52, { align: "center" });
    font(doc, 40, "bold"); ink(doc, C.ink); doc.text(String(s.date.getDate()), tx + tileW / 2, ty + 96, { align: "center" });

    let y = top + 30;
    font(doc, 9.5, "bold"); ink(doc, C.teal); doc.text(clean(t.when), x2, y - 4);
    y += 18;
    font(doc, 21, "bold"); ink(doc, C.ink); lines(doc, dL, x2, y, 25); y += dL.length * 25;
    font(doc, 16, "bold"); ink(doc, C.teal); doc.text(clean(hours(lang)), x2, y); y += 14 + 18;
    font(doc, 15, "bold"); ink(doc, C.ink); lines(doc, pL, x2, y, 19); y += pL.length * 19;
    if (aL.length) { font(doc, 12, "normal"); ink(doc, C.ink2); lines(doc, aL, x2, y - 2, 16); }

    // Body text: the communicator's words, shrunk if needed to stay on one page.
    const y0 = top + cardH + 32, bottom = PAGE.h - 78;
    let fs = 13.5;
    while (fs > 9 && y0 + drawBlocks(doc, blocks, M, y0, CW, fs, false) > bottom) fs -= 0.5;
    drawBlocks(doc, blocks, M, y0, CW, fs, true);

    // Footer.
    stroke(doc, C.line); doc.setLineWidth(0.8); doc.line(M, PAGE.h - 58, PAGE.w - M, PAGE.h - 58);
    font(doc, 9, "normal"); ink(doc, C.gray);
    doc.text(clean(t.footer(s.county) + (s.art && s.art.dataUrl ? t.artCredit : "")), M, PAGE.h - 40);
    doc.text(clean(t.stop(s.n, s.m)), PAGE.w - M, PAGE.h - 40, { align: "right" });
  }

  /**
   * Flyer PDF for the given stops (all of them, or one): an English page and a Spanish page each.
   * plan = { county, stops: [{ n, date, site, near }], flyer } as built by app.js.
   */
  function flyers(jsPDF, plan, only) {
    const doc = new jsPDF({ unit: "pt", format: "letter" });
    const split = splitFlyer(plan.flyer);
    const known = [];
    plan.stops.forEach((s) => [s.site, s.backup].forEach((p) => p && known.push(p.name, p.address)));
    const text = { en: parseFlyer(split.en, known), es: parseFlyer(split.es, known) };
    const stops = only ? plan.stops.filter((s) => s.n === only) : plan.stops;
    let first = true;
    for (const s of stops) {
      for (const lang of ["en", "es"]) {
        if (!first) doc.addPage();
        first = false;
        flyerPage(doc, lang, Object.assign({}, s, { m: plan.stops.length, county: plan.county, text: text[lang] }));
      }
    }
    return doc;
  }

  // ------------------------------------------------------------------ overview

  function needRGB(v) {
    const stops = [[0, [186, 230, 253]], [0.5, [96, 165, 250]], [1, [30, 64, 175]]];
    const x = Math.max(0, Math.min(1, Number(v) || 0));
    const i = x < 0.5 ? 0 : 1;
    const [x0, c0] = stops[i], [x1, c1] = stops[i + 1];
    const f = (x - x0) / (x1 - x0);
    return c0.map((c, k) => Math.round(c + (c1[k] - c) * f));
  }

  function polygon(doc, ring, P) {
    const pts = ring.map(([lng, lat]) => P(lat, lng));
    if (pts.length < 3) return;
    const d = pts.slice(1).map((p, i) => [p[0] - pts[i][0], p[1] - pts[i][1]]);
    doc.lines(d, pts[0][0], pts[0][1], [1, 1], "S", true);
  }

  function drawMap(doc, plan, x, y, w, h) {
    fill(doc, C.paper); stroke(doc, C.line); doc.setLineWidth(0.8);
    doc.roundedRect(x, y, w, h, 8, 8, "FD");
    const pts = plan.tracts.filter((t) => isFinite(t.lat) && isFinite(t.lng));
    plan.stops.forEach((st) => {
      if (st.lat != null) pts.push({ lat: st.lat, lng: st.lng });
      const g = st.outline, polys = !g ? [] : g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
      polys.forEach((p) => (p[0] || []).forEach(([lng, lat]) => pts.push({ lat, lng })));
    });
    if (!pts.length) return;
    let s = Infinity, n = -Infinity, wv = Infinity, e = -Infinity;
    pts.forEach((p) => { s = Math.min(s, p.lat); n = Math.max(n, p.lat); wv = Math.min(wv, p.lng); e = Math.max(e, p.lng); });
    const k = Math.cos(((s + n) / 2) * Math.PI / 180), pad = 22;
    const sx = Math.max((e - wv) * k, 1e-6), sy = Math.max(n - s, 1e-6);
    const scale = Math.min((w - 2 * pad) / sx, (h - 2 * pad) / sy);
    const ox = x + (w - sx * scale) / 2, oy = y + (h - sy * scale) / 2;
    const P = (lat, lng) => [ox + (lng - wv) * k * scale, oy + (n - lat) * scale];
    const inside = (lat, lng) => lat >= s && lat <= n && lng >= wv && lng <= e;

    // Every neighborhood as a dot, shaded by need: the county's shape and where need is.
    const r = Math.max(1.3, Math.min(4.2, 0.3 * Math.sqrt((w * h) / Math.max(1, plan.tracts.length))));
    plan.tracts.slice().sort((a, b) => (a.v || 0) - (b.v || 0)).forEach((t) => {
      if (!isFinite(t.lat)) return;
      const [px, py] = P(t.lat, t.lng);
      fill(doc, needRGB(t.v)); doc.circle(px, py, r, "F");
    });
    // Clinics.
    (plan.clinics || []).forEach((c) => {
      if (!isFinite(c.lat) || !inside(c.lat, c.lon)) return;
      const [px, py] = P(c.lat, c.lon);
      fill(doc, c.safety_net ? C.safety : C.other); stroke(doc, C.white); doc.setLineWidth(0.4);
      doc.rect(px - 1.8, py - 1.8, 3.6, 3.6, "FD");
    });
    // The stops' neighborhoods outlined, then numbered pins.
    stroke(doc, C.stop); doc.setLineWidth(1.4);
    plan.stops.forEach((st) => {
      const g = st.outline;
      if (!g) return;
      const polys = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
      polys.forEach((p) => p[0] && polygon(doc, p[0], P));
    });
    plan.stops.forEach((st) => {
      if (st.lat == null) return;
      const [px, py] = P(st.lat, st.lng);
      fill(doc, C.stop); stroke(doc, C.white); doc.setLineWidth(1.6);
      doc.circle(px, py, 10, "FD");
      font(doc, 11, "bold"); ink(doc, C.white); doc.text(String(st.n), px, py + 3.9, { align: "center" });
    });

    // Scale bar and north.
    const ptPerKm = scale / 111.32;
    const km = [1, 2, 5, 10, 20, 50].find((v) => v * ptPerKm >= 50) || 50;
    const bx = x + 14, by = y + h - 16, bl = km * ptPerKm;
    stroke(doc, C.ink2); doc.setLineWidth(1.2);
    doc.line(bx, by, bx + bl, by); doc.line(bx, by - 4, bx, by); doc.line(bx + bl, by - 4, bx + bl, by);
    font(doc, 8, "normal"); ink(doc, C.ink2); doc.text(`${km} km`, bx + bl + 5, by + 2.5);
    const nx = x + w - 20, ny = y + 18;
    fill(doc, C.ink2); doc.triangle(nx, ny - 8, nx - 4.5, ny + 3, nx + 4.5, ny + 3, "F");
    font(doc, 8, "bold"); doc.text("N", nx, ny + 13, { align: "center" });
  }

  function legend(doc, x, y) {
    font(doc, 8, "normal"); ink(doc, C.ink2);
    doc.text("Need for the van:", x, y + 3);
    let cx = x + 72;
    font(doc, 7.5, "normal"); ink(doc, C.gray); doc.text("lower", cx, y + 3); cx += 22;
    [0, 0.25, 0.5, 0.75, 1].forEach((v) => { fill(doc, needRGB(v)); doc.circle(cx + 4, y + 0.5, 3.6, "F"); cx += 10; });
    doc.text("higher", cx + 1, y + 3); cx += 40;
    const item = (draw, label) => { draw(cx, y); font(doc, 8, "normal"); ink(doc, C.ink2); doc.text(label, cx + 9, y + 3); cx += 9 + doc.getTextWidth(label) + 14; };
    item((ix, iy) => { fill(doc, C.stop); doc.circle(ix + 3, iy + 0.5, 3.6, "F"); }, "Stop");
    item((ix, iy) => { fill(doc, C.safety); doc.rect(ix + 0.5, iy - 2, 5, 5, "F"); }, "Clinic that takes uninsured patients");
    item((ix, iy) => { fill(doc, C.other); doc.rect(ix + 0.5, iy - 2, 5, 5, "F"); }, "Other clinic or hospital");
  }

  const pct = (v) => (v == null || !isFinite(v) ? "–" : `${Math.round(v)}%`);

  function stopCard(doc, st, x, y, w, fs, draw) {
    const pad = 10, tx = x + 36, tw = w - 36 - pad, lh = fs * 1.3;
    let h = pad + 2;
    const L = [];
    const add = (text, size, style, color, gap) => {
      const W = wrap(doc, text, tw, size, style);
      L.push({ W, size, style, color, y: h, lh: size * 1.3 });
      h += W.length * size * 1.3 + (gap || 0);
    };
    add(`${shortDate(st.date)}  ·  ${hours("en")}`, fs + 1.5, "bold", C.ink, 1);
    add(st.label, fs + 0.5, "bold", C.teal, 0);
    add(`${st.tractNo}  ·  ${st.pop != null ? Math.round(st.pop).toLocaleString("en-US") : "–"} people  ·  ${pct(st.uninsured)} uninsured  ·  ${pct(st.noCar)} no car  ·  ${st.km != null ? st.km.toFixed(1) : "–"} km to a clinic`, fs - 1, "normal", C.gray, 5);
    if (st.site) {
      add(`Park at: ${st.site.name}${st.kind ? ` (${st.kind})` : ""}`, fs, "bold", C.ink, 0);
      if (st.site.address) add(st.site.address, fs, "normal", C.ink2, 2);
      if (st.backup) add(`Backup: ${st.backup.name}${st.backup.address ? `, ${st.backup.address}` : ""}`, fs - 1, "normal", C.gray, 0);
    } else {
      add("No parking spot found yet. Ask the coordinator to look again, or choose one locally.", fs, "normal", C.stop, 0);
    }
    h += pad;
    if (draw) {
      fill(doc, C.white); stroke(doc, C.line); doc.setLineWidth(0.8);
      doc.roundedRect(x, y, w, h, 7, 7, "FD");
      fill(doc, C.stop); doc.circle(x + 19, y + pad + 9, 10, "F");
      font(doc, 11, "bold"); ink(doc, C.white); doc.text(String(st.n), x + 19, y + pad + 12.9, { align: "center" });
      L.forEach((l) => { font(doc, l.size, l.style); ink(doc, l.color); lines(doc, l.W, tx, y + l.y + l.size, l.lh); });
    }
    return h;
  }

  /** One landscape page: the map of all stops, and a card per stop with its date and place. */
  function overview(jsPDF, plan) {
    const doc = new jsPDF({ unit: "pt", format: "letter", orientation: "landscape" });
    const PW = 792, PH = 612, M = 36;
    const st = plan.stops;
    font(doc, 18, "bold"); ink(doc, C.ink);
    doc.text(clean(`${plan.county}: health van stops, next ${st.length} Saturday${st.length === 1 ? "" : "s"}`), M, 46);
    const made = new Date().toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
    const range = st.length ? `${shortDate(st[0].date)} to ${shortDate(st[st.length - 1].date)}` : "";
    font(doc, 9.5, "normal"); ink(doc, C.gray);
    doc.text(clean(`${range}  ·  ${hours("en")} at each stop  ·  ${plan.verdict}  ·  Made ${made}`), M, 63);

    const mapW = 420, mapH = 466, top = 80;
    drawMap(doc, plan, M, top, mapW, mapH);
    legend(doc, M, top + mapH + 16);

    const cx = M + mapW + 18, cw = PW - M - cx, avail = PH - 46 - top;
    let fs = 9.5;
    const total = (f) => st.reduce((a, s) => a + stopCard(doc, s, cx, 0, cw, f, false) + 8, -8);
    while (fs > 6.5 && total(fs) > avail) fs -= 0.5;
    let y = top;
    st.forEach((s) => { y += stopCard(doc, s, cx, y, cw, fs, true) + 8; });

    font(doc, 7.5, "normal"); ink(doc, C.gray);
    doc.text(clean("Distances are straight-line. Before booking, check each site's Saturday access, sidewalks and permission. "
      + "Need combines CDC modeled health estimates and Census figures; the map dots are neighborhood centers."), M, PH - 22, { maxWidth: PW - 2 * M });
    return doc;
  }

  const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

  const api = { splitFlyer, parseFlyer, parseSites, splitPlace, nextSaturdays, longDate, isoDate, hours, flyers, overview, slug };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HVP_PDF = api;
})(this);
