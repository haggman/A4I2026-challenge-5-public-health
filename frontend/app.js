/* Health Van Planner: chat with the clinic_planner coordinator, see its tracts on a map.
 *
 * Talks to the deployed ADK agent over its REST API (DEPLOY.md):
 *   POST /apps/{app}/users/{user}/sessions   create a session
 *   POST /run_sse                            send a message, stream events back
 *   GET  /apps/{app}/users/{user}/sessions/{id}   reload a conversation
 *
 * Everything the map shows comes from the agent's own tool responses in that event stream
 * (pick_stops, score_tracts, tract_profile, find_parking_sites) plus the planner's STOP_IDS line.
 * Tract outlines come from the Census Bureau's TIGERweb (2020 tracts).
 *
 * The nurse picks a county before her first message. The session is created with state
 * {county_fips}, and the agent looks up that county's dataset (agent/clinic_planner/counties.py).
 * counties/<fips>.json holds what the map needs up front: center, bounds, clinics, an example tract
 * (written by scripts/export_counties.py).
 */
(() => {
  "use strict";

  const CFG = Object.assign({}, window.HVP_CONFIG || {}, window.HVP_CONFIG_LOCAL || {});
  const AGENT = (CFG.agentUrl || "").replace(/\/+$/, "");
  const APP = CFG.appName || "clinic_planner";
  const DEFAULT_FIPS = (CFG.county && CFG.county.fips) || "13121";
  // The county of this conversation: counties/<fips>.json. Set by setCounty() before anything renders.
  let C = { fips: DEFAULT_FIPS, name: (CFG.county && CFG.county.name) || "Fulton County, GA",
            center: CFG.county && CFG.county.center, clinics: [], example_tract: "13121010214" };
  const tractRe = () => new RegExp(`\\b(${C.fips}\\d{6})\\b`, "g");

  const AGENT_NAMES = {
    coordinator: "Coordinator",
    clinic_plan_pipeline: "Plan pipeline",
    plan_and_audit: "Plan & audit",
    planner: "Planner",
    auditor: "Equity auditor",
    site_scout: "Site scout",
    communicator: "Flyer writer",
    clinic_plan_assembler: "Clinic plan",
  };
  const TOOL_NAMES = {
    pick_stops: "picking the stops",
    score_tracts: "ranking neighborhoods",
    equity_audit: "checking who the plan reaches",
    record_audit: "recording its verdict",
    find_parking_sites: "looking for places to park",
    tract_profile: "looking up a neighborhood",
    regional_illness_trend: "checking illness trends",
    air_quality_summary: "checking air quality",
    execute_sql_readonly: "querying BigQuery",
    get_table_info: "reading a table schema",
    list_table_ids: "listing tables",
    get_dataset_info: "reading the dataset",
    transfer_to_agent: "handing off",
  };
  // Agents whose text is the answer the nurse reads. Everyone else's goes in "behind the scenes".
  const SPEAKERS = new Set(["coordinator", "clinic_plan_assembler"]);

  const SUGGESTIONS = () => [
    ["Plan next month's four Saturday stops.", "Planner + equity auditor + site scout, about 1–3 minutes"],
    [`Tell me about tract ${C.example_tract}.`, "One neighborhood's numbers"],
    ["Is flu or COVID rising around here?", "Regional emergency-room trends"],
    ["Which clinics that take uninsured patients are open the most hours?", "Ad-hoc data question"],
  ];

  // ------------------------------------------------------------------ state
  const S = {
    userId: null,
    sessionId: null,
    running: false,
    tracts: {},          // geo_id -> merged numbers from any tool response
    parking: {},         // geo_id -> find_parking_sites response
    names: {},           // geo_id -> "Census Tract 76.04"
    run: null,           // current plan run: { proposals: [[ids]], final: [ids], verdict }
    plan: null,          // last plan shown on the map (same shape as run)
    selected: null,
    served: new Set(),
  };

  const $ = (id) => document.getElementById(id);
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch { /* private mode */ } },
  };

  // ------------------------------------------------------------------ helpers
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v) => (v === null || v === undefined || v === "" || isNaN(Number(v)) ? null : Number(v));
  const fmtPct = (v) => (num(v) === null ? "–" : `${num(v).toFixed(1)}%`);
  const fmtInt = (v) => (num(v) === null ? "–" : Math.round(num(v)).toLocaleString());
  const fmtKm = (v) => (num(v) === null ? "–" : `${num(v).toFixed(1)} km`);
  const pick = (o, ...keys) => { for (const k of keys) if (o && o[k] !== undefined) return o[k]; return undefined; };
  const shortId = (g) => g.slice(5);
  const tractLabel = (g) => S.names[g] || `Tract ${shortId(g)}`;

  function mdToHtml(src) {
    const lines = String(src || "").replace(/\r/g, "").split("\n");
    const out = [];
    let list = null;
    const inline = (t) => esc(t)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(tractRe(), (g) => `<button type="button" class="tract-chip" data-geo="${g}">${g}</button>`);
    const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (const raw of lines) {
      const line = raw.trimEnd();
      let m;
      if (!line.trim()) { close(); continue; }
      if ((m = line.match(/^\s*(#{1,4})\s+(.*)$/))) {
        close();
        const lvl = Math.min(4, m[1].length + 1);
        out.push(`<h${lvl}>${inline(m[2])}</h${lvl}>`);
      } else if ((m = line.match(/^\s*[-*•]\s+(.*)$/))) {
        if (list !== "ul") { close(); out.push("<ul>"); list = "ul"; }
        out.push(`<li>${inline(m[1])}</li>`);
      } else if ((m = line.match(/^\s*(\d+)[.)]\s+(.*)$/))) {
        if (list !== "ol") { close(); out.push(`<ol start="${m[1]}">`); list = "ol"; }
        out.push(`<li>${inline(m[2])}</li>`);
      } else {
        close();
        out.push(`<p>${inline(line)}</p>`);
      }
    }
    close();
    return out.join("");
  }

  // ------------------------------------------------------------------ agent API
  async function api(path, opts = {}) {
    const res = await fetch(AGENT + path, {
      ...opts,
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      const err = new Error(`HTTP ${res.status}${body ? `: ${body.slice(0, 200)}` : ""}`);
      err.status = res.status;
      throw err;
    }
    return res;
  }

  async function createSession() {
    const res = await api(`/apps/${APP}/users/${encodeURIComponent(S.userId)}/sessions`, {
      method: "POST", body: JSON.stringify({ state: { county_fips: C.fips } }),
    });
    const s = await res.json();
    S.sessionId = s.id;
    store.set("hvp.session", s.id);
    return s;
  }

  async function loadSession(id) {
    const res = await api(`/apps/${APP}/users/${encodeURIComponent(S.userId)}/sessions/${encodeURIComponent(id)}`);
    return res.json();
  }

  async function runStream(text, onEvent) {
    const res = await api("/run_sse", {
      method: "POST",
      headers: { Accept: "text/event-stream" },
      body: JSON.stringify({
        appName: APP, userId: S.userId, sessionId: S.sessionId,
        newMessage: { role: "user", parts: [{ text }] },
        streaming: false,
      }),
    });
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        const data = chunk.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim()).join("\n");
        if (!data) continue;
        let ev;
        try { ev = JSON.parse(data); } catch { continue; }
        if (ev && ev.error) throw new Error(ev.error);
        onEvent(ev);
      }
    }
  }

  // ------------------------------------------------------------------ chat rendering
  const log = $("log");

  function scrollDown() { log.scrollTop = log.scrollHeight; }

  function addUser(text) {
    $("welcome").hidden = true;
    const el = document.createElement("div");
    el.className = "msg user";
    el.textContent = text;
    log.appendChild(el);
    scrollDown();
  }

  // One "turn" = everything the agent produced for one user message.
  function newTurn() {
    $("welcome").hidden = true;
    const wrap = document.createElement("div");
    wrap.className = "turn";
    const details = document.createElement("details");
    details.className = "trace";
    details.hidden = true;
    details.innerHTML = `<summary>Behind the scenes</summary><ol></ol>`;
    log.appendChild(wrap);
    log.appendChild(details);
    return { wrap, details, steps: details.querySelector("ol"), count: 0 };
  }

  function addAgentText(turn, author, text) {
    const el = document.createElement("div");
    el.className = `msg agent${author === "clinic_plan_assembler" ? " plan" : ""}`;
    el.innerHTML = `<div class="who">${esc(AGENT_NAMES[author] || author)}</div><div class="bubble">${mdToHtml(text)}</div>`;
    turn.wrap.appendChild(el);
    scrollDown();
  }

  function addError(turn, text) {
    const el = document.createElement("div");
    el.className = "msg agent error";
    el.innerHTML = `<div class="bubble">${esc(text)}</div>`;
    (turn ? turn.wrap : log).appendChild(el);
    scrollDown();
  }

  function addStep(turn, author, html, longText) {
    turn.details.hidden = false;
    turn.count += 1;
    turn.details.querySelector("summary").textContent = `Behind the scenes · ${turn.count} step${turn.count === 1 ? "" : "s"}`;
    const li = document.createElement("li");
    const body = longText
      ? `<details><summary>${html}</summary><pre>${esc(longText)}</pre></details>`
      : `<span>${html}</span>`;
    li.innerHTML = `<span class="agent ${esc(author)}">${esc(AGENT_NAMES[author] || author)}</span>${body}`;
    turn.steps.appendChild(li);
  }

  // ------------------------------------------------------------------ event handling
  function handleEvent(ev, turn, live) {
    const author = ev.author || "agent";
    const parts = (ev.content && ev.content.parts) || [];
    const actions = ev.actions || {};
    const delta = pick(actions, "stateDelta", "state_delta") || {};

    if (author === "user") return; // replay: user bubbles are drawn by the caller
    if (ev.partial) return;
    const inv = pick(ev, "invocationId", "invocation_id") || null;

    for (const p of parts) {
      if (p.thought) continue;
      const fc = pick(p, "functionCall", "function_call");
      const fr = pick(p, "functionResponse", "function_response");
      if (fc) {
        const name = fc.name;
        if (name === "transfer_to_agent") {
          const to = fc.args && (fc.args.agent_name || fc.args.agentName);
          addStep(turn, author, `handed off to ${esc(AGENT_NAMES[to] || to)}`);
        } else {
          const what = TOOL_NAMES[name] || name;
          const arg = fc.args && (fc.args.geo_id || (fc.args.stop_geo_ids && fc.args.stop_geo_ids.join(", ")));
          addStep(turn, author, `${esc(what)}${arg ? ` <code>${esc(arg)}</code>` : ""}`);
        }
        if (live) setStatus(`${AGENT_NAMES[author] || author}: ${TOOL_NAMES[name] || name}…`);
      } else if (fr) {
        absorbToolResult(fr.name, fr.response || {}, turn, author, inv);
      } else if (p.text && p.text.trim()) {
        if (SPEAKERS.has(author)) {
          addAgentText(turn, author, p.text);
        } else {
          const first = p.text.trim().split("\n")[0].slice(0, 90);
          addStep(turn, author, esc(first), p.text.trim());
        }
        if (live) setStatus(`${AGENT_NAMES[author] || author} is done; continuing…`);
      }
    }

    if (typeof delta.plan === "string") absorbPlanText(delta.plan, inv);
    if (delta.audit_verdict && S.run && delta.audit_verdict !== "not audited") {
      S.run.verdict = delta.audit_verdict;
      showPlan(S.run);
    }
  }

  // One plan run per invocation (one user message). A second planner round in the same
  // invocation adds a proposal to the same run, so tracts the auditor sent back stay visible.
  function startRun(inv) {
    if (S.run && (inv === undefined || S.run.inv === inv)) return;
    S.run = { inv, proposals: [], final: [], verdict: "pending" };
  }

  function mergeTract(t) {
    if (!t || !t.geo_id) return;
    const g = String(t.geo_id).padStart(11, "0");
    S.tracts[g] = Object.assign({}, S.tracts[g] || {}, t, { geo_id: g });
  }

  function absorbToolResult(name, r, turn, author, inv) {
    const resp = r.result !== undefined && typeof r.result === "object" ? r.result : r;
    if (name === "pick_stops" && Array.isArray(resp.stops)) {
      resp.stops.forEach(mergeTract);
      startRun(inv);
      S.run.proposals.push(resp.stops.map((s) => s.geo_id));
      S.run.final = resp.stops.map((s) => s.geo_id);
      showPlan(S.run);
    } else if (name === "score_tracts" && Array.isArray(resp.tracts)) {
      resp.tracts.forEach(mergeTract);
    } else if (name === "tract_profile" && resp.found && resp.tract) {
      mergeTract(resp.tract);
      selectTract(resp.tract.geo_id, { quiet: true });
    } else if (name === "find_parking_sites" && resp.found && resp.geo_id) {
      S.parking[resp.geo_id] = resp;
      if (S.selected === resp.geo_id) renderDetail();
    } else if (name === "record_audit" && resp.verdict) {
      const ok = resp.verdict === "approved";
      addStep(turn, author, ok ? `<span class="ok">approved the plan</span>` : `<span class="rej">sent the plan back</span>`);
    }
  }

  function absorbPlanText(text, inv) {
    const m = text.match(/STOP_IDS:\s*([0-9,\s]+)/);
    if (!m) return;
    const ids = m[1].split(/[,\s]+/).filter((x) => /^\d{11}$/.test(x));
    if (!ids.length) return;
    startRun(inv);
    S.run.final = ids;
    if (!S.run.proposals.length || S.run.proposals[S.run.proposals.length - 1].join() !== ids.join()) {
      S.run.proposals.push(ids);
    }
    showPlan(S.run);
  }

  // ------------------------------------------------------------------ sending
  let statusTimer = null;
  function setStatus(text) { $("status-text").textContent = text; }

  function setRunning(on) {
    S.running = on;
    $("send").disabled = on;
    $("status").hidden = !on;
    clearInterval(statusTimer);
    if (on) {
      const t0 = Date.now();
      const tick = () => {
        const s = Math.floor((Date.now() - t0) / 1000);
        $("status-elapsed").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      };
      tick();
      statusTimer = setInterval(tick, 1000);
    }
  }

  async function send(text) {
    text = text.trim();
    if (!text || S.running) return;
    addUser(text);
    const turn = newTurn();
    setRunning(true);
    setStatus("Coordinator is thinking…");
    try {
      if (!S.sessionId) await createSession();
      await runStream(text, (ev) => handleEvent(ev, turn, true));
      if (!turn.wrap.children.length) addError(turn, "The coordinator finished without a reply. Open “Behind the scenes” to see what happened.");
      setConn(true);
    } catch (e) {
      addError(turn, `Couldn't reach the coordinator (${e.message}). Check your connection and try again.`);
      setConn(false, e.message);
    } finally {
      setRunning(false);
    }
  }

  function setConn(ok, why) {
    const c = $("conn");
    c.classList.toggle("ok", !!ok);
    c.classList.toggle("err", !ok);
    c.querySelector(".label").textContent = ok ? "Coordinator online" : "Coordinator unreachable";
    c.title = why || "Connection to the coordinator";
  }

  // ------------------------------------------------------------------ plan strip
  function planStatus(id, plan) {
    if (!plan) return null;
    const i = plan.final.indexOf(id);
    if (i >= 0) return { kind: "stop", n: i + 1 };
    const all = new Set(plan.proposals.flat());
    if (all.has(id)) return { kind: "rejected" };
    return null;
  }

  function showPlan(run) {
    S.plan = run;
    const box = $("stops");
    const row = $("stops-row");
    const rejected = [...new Set(run.proposals.flat())].filter((g) => !run.final.includes(g));
    box.hidden = !run.final.length;
    $("stops-title").textContent = `Plan · ${run.final.length} stop${run.final.length === 1 ? "" : "s"}`;
    const v = $("verdict");
    v.className = `verdict ${run.verdict === "approved" ? "approved" : run.verdict === "rejected" ? "rejected" : "pending"}`;
    v.textContent = run.verdict === "approved" ? "Auditor approved"
      : run.verdict === "rejected" ? "Auditor sent it back" : "Waiting for the auditor";
    row.innerHTML = "";
    const card = (g, rej, n) => {
      const t = S.tracts[g] || {};
      const b = document.createElement("button");
      b.type = "button";
      b.className = `stop-card${rej ? " rejected" : ""}${S.selected === g ? " sel" : ""}`;
      b.dataset.geo = g;
      b.innerHTML = `<div class="t"><span class="n">${rej ? "✕" : n}</span>${esc(tractLabel(g))}
          ${S.served.has(g) ? '<span class="served">✓ serving</span>' : ""}</div>
        <div>${fmtPct(t.pct_uninsured)} uninsured · ${fmtPct(t.pct_no_vehicle)} no car</div>`;
      b.title = rej ? "Proposed earlier, then dropped after the audit" : "Click to zoom the map here";
      row.appendChild(b);
    };
    run.final.forEach((g, i) => card(g, false, i + 1));
    rejected.forEach((g) => card(g, true));
    M.drawPlan();
    M.drawOutlines();
    // Fetch outlines (and official tract names) once per tract, then redraw with them. Tracts
    // already fetched are skipped, so the redraw cannot loop.
    const missing = [...run.final, ...rejected].filter((g) => outlines[g] === undefined);
    if (missing.length) Promise.all(missing.map(fetchTract)).then(() => { if (S.plan === run) showPlan(run); });
  }

  // ------------------------------------------------------------------ tract outlines (TIGERweb)
  const outlines = {}; // geo_id -> GeoJSON Feature | null
  const pending = {};

  function fetchTract(g) {
    if (outlines[g] !== undefined) return Promise.resolve(outlines[g]);
    if (pending[g]) return pending[g];
    const q = new URLSearchParams({ where: `GEOID='${g}'`, outFields: "GEOID,NAME", outSR: "4326", f: "geojson" });
    pending[g] = fetch(`${CFG.tractService}/query?${q}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((fc) => {
        const f = fc && fc.features && fc.features[0];
        outlines[g] = f || null;
        if (f && f.properties && f.properties.NAME) S.names[g] = f.properties.NAME;
        return outlines[g];
      })
      .catch(() => { outlines[g] = null; return null; })
      .finally(() => { delete pending[g]; });
    return pending[g];
  }

  async function tractAt(lat, lng) {
    const q = new URLSearchParams({
      geometry: `${lng},${lat}`, geometryType: "esriGeometryPoint", inSR: "4326",
      spatialRel: "esriSpatialRelIntersects", outFields: "GEOID,NAME", outSR: "4326", f: "geojson",
    });
    const r = await fetch(`${CFG.tractService}/query?${q}`);
    const fc = r.ok ? await r.json() : null;
    const f = fc && fc.features && fc.features[0];
    if (!f) return null;
    const g = f.properties.GEOID;
    outlines[g] = f;
    S.names[g] = f.properties.NAME;
    return g;
  }

  // ------------------------------------------------------------------ selection + detail panel
  async function selectTract(g, opts = {}) {
    g = String(g).padStart(11, "0");
    S.selected = g;
    renderDetail();
    if (S.plan) document.querySelectorAll(".stop-card").forEach((c) => c.classList.toggle("sel", c.dataset.geo === g));
    await fetchTract(g);
    renderDetail();
    M.focusTract(g, opts);
  }

  function centroidOf(g) {
    const t = S.tracts[g];
    if (t && num(t.latitude) !== null) return { lat: num(t.latitude), lng: num(t.longitude) };
    const f = outlines[g];
    if (!f) return null;
    const pts = [];
    const walk = (c) => (typeof c[0] === "number" ? pts.push(c) : c.forEach(walk));
    walk(f.geometry.coordinates);
    if (!pts.length) return null;
    const lng = pts.reduce((a, p) => a + p[0], 0) / pts.length;
    const lat = pts.reduce((a, p) => a + p[1], 0) / pts.length;
    return { lat, lng };
  }

  const METRICS = [
    ["total_pop", "people live here", fmtInt],
    ["pct_uninsured", "adults 18–64 uninsured", fmtPct],
    ["pct_no_vehicle", "households with no car", fmtPct],
    ["pct_age_65_plus", "aged 65 or older", fmtPct],
    ["km_to_safety_net", "to a clinic that takes uninsured patients", fmtKm],
    ["km_to_any_care", "to any federal care site", fmtKm],
    ["pct_checkup", "had a checkup last year", fmtPct],
    ["pct_mobility_difficulty", "trouble walking or climbing stairs", fmtPct],
    ["pct_no_internet", "households with no internet", fmtPct],
    ["van_score", "van score (0–1, higher = more need)", (v) => (num(v) === null ? "–" : num(v).toFixed(2))],
  ];

  function renderDetail() {
    const g = S.selected;
    const panel = $("detail");
    if (!g) { panel.hidden = true; return; }
    panel.hidden = false;
    const t = S.tracts[g] || {};
    const inCounty = g.startsWith(C.fips);
    const st = planStatus(g, S.plan);
    const served = S.served.has(g);
    const badges = [];
    if (!inCounty) badges.push(`<span class="badge out">Outside ${esc(C.name)}</span>`);
    if (st && st.kind === "stop") badges.push(`<span class="badge stop">Stop ${st.n} in the plan</span>`);
    if (st && st.kind === "rejected") badges.push(`<span class="badge rejected">Dropped after the audit</span>`);
    if (served) badges.push(`<span class="badge serve">✓ You chose to serve this tract</span>`);

    const known = METRICS.filter(([k]) => num(t[k]) !== null);
    const metrics = known.length
      ? `<div class="metrics">${known.map(([k, l, f]) => {
          let v = f(t[k]);
          if (k === "pct_uninsured" && num(t.approx_uninsured_people) !== null) v += ` <small>(~${fmtInt(t.approx_uninsured_people)})</small>`;
          return `<div class="metric"><div class="v">${v}</div><div class="l">${esc(l)}</div></div>`;
        }).join("")}</div>
        <p class="scale">Census tract scale. Health rates are CDC modeled estimates, not counts. Distances are straight-line to federally recognized sites only.</p>`
      : `<p class="empty-note">${inCounty
          ? "The coordinator hasn't looked at this tract yet. Ask it for the numbers."
          : "This conversation covers " + esc(C.name) + ". Start a new conversation to pick another county."}</p>`;

    const pk = S.parking[g];
    let parking = "";
    if (pk && pk.candidates && pk.candidates.length) {
      parking = `<h4>Parking candidates near the center</h4><ul class="park-list">${pk.candidates.slice(0, 5).map((c, i) => `
        <li><button type="button" data-park="${i}">
          ${i === 0 ? '<div class="top">TOP RANKED</div>' : ""}
          <b>${esc(c.name)}</b><br>${esc(c.address || "")}<br>
          ${esc(String(c.kind || "").replace(/_/g, " "))} · ${fmtKm(c.km_from_tract_center)} from center${num(c.km_to_nearest_transit_stop) !== null ? ` · bus stop ${fmtKm(c.km_to_nearest_transit_stop)}` : ""}
        </button></li>`).join("")}</ul>
        <p class="scale">Ranked by the site scout's search (kind of place, walking distance, nearest bus stop). Its pick and backup are in the Clinic Plan above. ${esc(pk.check_on_the_ground || "")} Place data: Google Maps.</p>`;
    }

    const center = centroidOf(g);
    const mapsLink = center ? `https://www.google.com/maps/search/?api=1&query=${center.lat.toFixed(5)},${center.lng.toFixed(5)}` : null;

    $("detail-body").innerHTML = `
      <h3>${esc(tractLabel(g))}</h3>
      <div class="geo">${esc(g)}</div>
      ${badges.length ? `<div class="badges">${badges.join("")}</div>` : ""}
      ${metrics}
      ${parking}
      <div class="actions">
        ${inCounty ? `<button type="button" class="btn serve${served ? " on" : ""}" id="serve-btn">${served ? "✓ Serving this tract" : "Serve this tract"}</button>` : ""}
        ${inCounty ? `<button type="button" class="btn" id="ask-btn">Ask the coordinator</button>` : ""}
        ${mapsLink ? `<a class="btn" href="${mapsLink}" target="_blank" rel="noopener">Open in Google Maps</a>` : ""}
      </div>`;

    const sb = $("serve-btn");
    if (sb) sb.onclick = () => toggleServe(g);
    const ab = $("ask-btn");
    if (ab) ab.onclick = () => send(`Tell me about tract ${g}. Why would or wouldn't the van go there?`);
    $("detail-body").querySelectorAll("[data-park]").forEach((b) => {
      b.onclick = () => M.focusParking(g, Number(b.dataset.park));
    });
  }

  function toggleServe(g) {
    if (S.served.has(g)) S.served.delete(g); else S.served.add(g);
    store.set("hvp.served", JSON.stringify([...S.served]));
    renderServing();
    renderDetail();
    if (S.plan) showPlan(S.plan);
    M.drawOutlines();
  }

  function renderServing() {
    const el = $("serving-summary");
    const n = S.served.size;
    el.hidden = !n;
    el.textContent = n === 1 ? `Serving: ${tractLabel([...S.served][0])}` : `Serving ${n} tracts`;
    el.title = [...S.served].join(", ");
  }

  // ------------------------------------------------------------------ map
  const M = {
    map: null, ready: false, markers: [], parkMarkers: [], clinicMarkers: [], info: null,
    AdvancedMarker: null, clinics: [],

    async init() {
      if (!CFG.mapsApiKey) {
        this.fallback(`<h3>Add a Google Maps API key</h3>
          <p>The chat works without it. To see the map, create <code>frontend/config.local.js</code> with:</p>
          <p><code>window.HVP_CONFIG_LOCAL = { mapsApiKey: "AIza…" };</code></p>
          <p>The key needs the Maps JavaScript API enabled. Restrict it to your site's address.</p>`);
        return;
      }
      try {
        await loadMapsScript(CFG.mapsApiKey);
        const { Map } = await google.maps.importLibrary("maps");
        const { AdvancedMarkerElement } = await google.maps.importLibrary("marker");
        this.AdvancedMarker = AdvancedMarkerElement;
        const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
        const opts = {
          center: C.center, zoom: CFG.county.zoom || 10, mapId: CFG.mapId || "DEMO_MAP_ID",
          streetViewControl: false, mapTypeControl: false, fullscreenControl: true, clickableIcons: false,
          gestureHandling: "greedy",
        };
        if (google.maps.ColorScheme) opts.colorScheme = dark ? google.maps.ColorScheme.DARK : google.maps.ColorScheme.LIGHT;
        this.map = new Map($("map"), opts);
        this.info = new google.maps.InfoWindow();
        this.map.data.setStyle((f) => this.styleFor(f));
        this.map.data.addListener("click", (e) => selectTract(e.feature.getProperty("GEOID")));
        this.map.addListener("click", async (e) => {
          this.info.close();
          const g = await tractAt(e.latLng.lat(), e.latLng.lng()).catch(() => null);
          if (g) selectTract(g, { keepZoom: true });
        });
        this.ready = true;
        if (!S.plan && !S.selected) this.fitCounty();
        this.drawClinics();
        if (S.plan) this.drawPlan();
        this.drawOutlines();
        if (S.selected) this.focusTract(S.selected, {});
      } catch (e) {
        this.fallback(`<h3>The map couldn't load</h3><p>${esc(e.message)}</p>
          <p>Check that the key in <code>config.local.js</code> has the Maps JavaScript API enabled and allows this address.</p>`);
      }
    },

    fallback(html) {
      const el = $("map-fallback");
      el.innerHTML = `<div class="card">${html}</div>`;
      el.hidden = false;
      $("legend").hidden = true;
    },

    // A new county: its clinics, and the map moved to it.
    showCounty() {
      this.clinics = C.clinics || [];
      if (!this.ready) return;
      this.drawClinics();
      this.fitCounty();
    },

    fitCounty() {
      const b = C.bounds;
      if (!b) { if (C.center) this.map.setCenter(C.center); return; }
      this.map.fitBounds({ south: b.s, north: b.n, west: b.w, east: b.e }, 24);
    },

    marker(pos, el, title, z) {
      return new this.AdvancedMarker({ map: this.map, position: pos, content: el, title, zIndex: z, gmpClickable: true });
    },

    drawClinics() {
      if (!this.ready) return;
      this.clinicMarkers.forEach((m) => (m.map = null));
      this.clinicMarkers = [];
      const show = $("toggle-clinics").checked;
      if (!show) return;
      for (const c of this.clinics) {
        if (num(c.lat) === null) continue;
        const el = document.createElement("div");
        el.className = `mk-clinic${c.safety_net ? "" : " hosp"}`;
        const m = this.marker({ lat: c.lat, lng: c.lon }, el, c.name, 1);
        m.addListener("click", () => {
          this.info.setContent(`<div class="iw"><b>${esc(c.name)}</b><br><span class="muted">${esc(c.site_kind)}${c.safety_net ? " · takes uninsured patients" : ""}${c.hours_per_week ? ` · ${c.hours_per_week} h/week` : ""}</span></div>`);
          this.info.open({ map: this.map, anchor: m });
        });
        this.clinicMarkers.push(m);
      }
    },

    drawPlan() {
      if (!this.ready || !S.plan) return;
      this.markers.forEach((m) => (m.map = null));
      this.markers = [];
      const plan = S.plan;
      const rejected = [...new Set(plan.proposals.flat())].filter((g) => !plan.final.includes(g));
      const bounds = new google.maps.LatLngBounds();
      plan.final.forEach((g, i) => {
        const c = centroidOf(g);
        if (!c) return;
        const el = document.createElement("div");
        el.className = `mk-stop${S.selected === g ? " sel" : ""}${S.served.has(g) ? " served" : ""}`;
        el.innerHTML = `<span>${i + 1}</span>`;
        const m = this.marker(c, el, `Stop ${i + 1}: ${tractLabel(g)}`, 10);
        m.addListener("click", () => selectTract(g));
        this.markers.push(m);
        bounds.extend(c);
      });
      rejected.forEach((g) => {
        const c = centroidOf(g);
        if (!c) return;
        const el = document.createElement("div");
        el.className = "mk-rej";
        el.textContent = "✕";
        const m = this.marker(c, el, `${tractLabel(g)}: dropped after the audit`, 5);
        m.addListener("click", () => selectTract(g));
        this.markers.push(m);
        bounds.extend(c);
      });
      if (!S.selected && !bounds.isEmpty()) this.map.fitBounds(bounds, { top: 110, bottom: 40, left: 40, right: 40 });
    },

    drawOutlines() {
      if (!this.ready) return;
      const want = new Set([...(S.plan ? S.plan.final : []), ...S.served]);
      if (S.selected) want.add(S.selected);
      this.map.data.forEach((f) => { if (!want.has(f.getProperty("GEOID"))) this.map.data.remove(f); });
      const have = new Set();
      this.map.data.forEach((f) => have.add(f.getProperty("GEOID")));
      for (const g of want) {
        if (!have.has(g) && outlines[g]) this.map.data.addGeoJson(outlines[g]);
      }
      this.map.data.setStyle((f) => this.styleFor(f));
    },

    styleFor(f) {
      const g = f.getProperty("GEOID");
      const css = getComputedStyle(document.documentElement);
      const col = (v) => css.getPropertyValue(v).trim();
      if (g === S.selected) return { fillColor: col("--brand"), fillOpacity: 0.18, strokeColor: col("--brand"), strokeWeight: 3, zIndex: 3 };
      if (S.served.has(g)) return { fillColor: col("--serve"), fillOpacity: 0.14, strokeColor: col("--serve"), strokeWeight: 2, zIndex: 2 };
      return { fillColor: col("--stop"), fillOpacity: 0.08, strokeColor: col("--stop"), strokeWeight: 1.5, zIndex: 1 };
    },

    focusTract(g, opts) {
      if (!this.ready) return;
      this.drawOutlines();
      this.drawPlan();
      this.drawParking(g);
      const f = outlines[g];
      if (f) {
        const b = new google.maps.LatLngBounds();
        const walk = (c) => (typeof c[0] === "number" ? b.extend({ lat: c[1], lng: c[0] }) : c.forEach(walk));
        walk(f.geometry.coordinates);
        (S.parking[g] && S.parking[g].candidates || []).slice(0, 5).forEach((c) => b.extend({ lat: c.latitude, lng: c.longitude }));
        if (!(opts && opts.keepZoom)) {
          const wide = window.innerWidth > 860;
          this.map.fitBounds(b, { top: S.plan ? 130 : 40, bottom: 40, left: wide ? 410 : 30, right: 40 });
        }
      } else {
        const c = centroidOf(g);
        if (c) { this.map.panTo(c); this.map.setZoom(14); }
      }
    },

    drawParking(g) {
      if (!this.ready) return;
      this.parkMarkers.forEach((m) => (m.map = null));
      this.parkMarkers = [];
      const pk = S.parking[g];
      if (!pk || !pk.candidates) return;
      pk.candidates.slice(0, 5).forEach((c, i) => {
        const el = document.createElement("div");
        el.className = `mk-park${i === 0 ? " top" : ""}`;
        el.textContent = "P";
        const m = this.marker({ lat: c.latitude, lng: c.longitude }, el, c.name, 20 - i);
        m.addListener("click", () => this.openParking(c, m));
        this.parkMarkers.push(m);
      });
    },

    openParking(c, m) {
      const dir = `https://www.google.com/maps/dir/?api=1&destination=${c.latitude},${c.longitude}`;
      this.info.setContent(`<div class="iw"><b>${esc(c.name)}</b><br>${esc(c.address || "")}<br>
        <span class="muted">${esc(String(c.kind || "").replace(/_/g, " "))} · ${fmtKm(c.km_from_tract_center)} from the neighborhood center${num(c.km_to_nearest_transit_stop) !== null ? ` · bus stop ${fmtKm(c.km_to_nearest_transit_stop)}` : ""}</span><br>
        <a href="${dir}" target="_blank" rel="noopener">Directions</a></div>`);
      this.info.open({ map: this.map, anchor: m });
    },

    focusParking(g, i) {
      if (!this.ready) return;
      const c = S.parking[g] && S.parking[g].candidates[i];
      const m = this.parkMarkers[i];
      if (!c || !m) return;
      this.map.panTo({ lat: c.latitude, lng: c.longitude });
      if (this.map.getZoom() < 15) this.map.setZoom(15);
      this.openParking(c, m);
    },
  };

  function loadMapsScript(key) {
    return new Promise((resolve, reject) => {
      if (window.google && window.google.maps && window.google.maps.importLibrary) return resolve();
      window.__hvpMapsReady = () => resolve();
      window.gm_authFailure = () => M.fallback(`<h3>Google rejected the Maps API key</h3>
        <p>Check that the Maps JavaScript API is enabled for the key and that its referrer restrictions allow <code>${esc(location.origin)}</code>.</p>`);
      const s = document.createElement("script");
      s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(key)}&v=weekly&loading=async&libraries=marker&callback=__hvpMapsReady`;
      s.async = true;
      s.onerror = () => reject(new Error("Could not load the Google Maps script."));
      document.head.appendChild(s);
    });
  }

  // ------------------------------------------------------------------ boot
  async function restore(id) {
    const s = await loadSession(id);
    S.sessionId = s.id;
    await setCounty((s.state && s.state.county_fips) || DEFAULT_FIPS);
    let turn = null;
    for (const ev of s.events || []) {
      if (ev.author === "user") {
        const text = ((ev.content && ev.content.parts) || []).map((p) => p.text || "").join("").trim();
        if (text) addUser(text);
        turn = newTurn();
        continue;
      }
      if (!turn) turn = newTurn();
      handleEvent(ev, turn, false);
    }
    const st = s.state || {};
    if (typeof st.plan === "string") absorbPlanText(st.plan);
    if (S.run && st.audit_verdict && st.audit_verdict !== "not audited") { S.run.verdict = st.audit_verdict; showPlan(S.run); }
  }

  function resetChat() {
    store.del("hvp.session");
    location.reload();
  }

  // ------------------------------------------------------------------ county
  let COUNTY_LIST = [];

  async function setCounty(fips) {
    if (C.fips === fips && C.loaded) return;
    try {
      const r = await fetch(`counties/${encodeURIComponent(fips)}.json`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      C = Object.assign(await r.json(), { loaded: true });
    } catch (e) {
      if (fips !== DEFAULT_FIPS) return setCounty(DEFAULT_FIPS);
      C.loaded = true;
    }
    store.set("hvp.county", C.fips);
    $("county-name").textContent = `${C.name} · mobile clinic outreach`;
    renderSuggestions();
    renderCountyPicker();
    M.showCounty();
  }

  function renderSuggestions() {
    const sug = $("suggestions");
    sug.innerHTML = "";
    for (const [q, hint] of SUGGESTIONS()) {
      const b = document.createElement("button");
      b.type = "button";
      b.innerHTML = `${esc(q)}<small>${esc(hint)}</small>`;
      b.onclick = () => send(q);
      sug.appendChild(b);
    }
  }

  function renderCountyPicker() {
    const box = $("county-picker");
    if (!COUNTY_LIST.length) { box.hidden = true; return; }
    box.hidden = false;
    box.innerHTML = COUNTY_LIST.map((c) => `
      <button type="button" role="radio" aria-checked="${c.fips === C.fips}" data-county="${esc(c.fips)}"
        class="${c.fips === C.fips ? "on" : ""}">
        <b>${esc(c.name)}</b><small>${esc(c.blurb || "")}</small>
      </button>`).join("");
  }

  async function chooseCounty(fips) {
    if (S.running || fips === C.fips) return;
    // The county is fixed when the session is created; this conversation is still empty, so
    // start the session over for the new county on the first message.
    S.sessionId = null;
    store.del("hvp.session");
    S.selected = null;
    renderDetail();
    await setCounty(fips);
  }

  async function boot() {
    try { S.served = new Set(JSON.parse(store.get("hvp.served") || "[]")); } catch { S.served = new Set(); }
    renderServing();

    S.userId = store.get("hvp.user");
    if (!S.userId) {
      S.userId = `nurse-${Math.random().toString(36).slice(2, 10)}`;
      store.set("hvp.user", S.userId);
    }

    $("county-picker").addEventListener("click", (e) => {
      const b = e.target.closest("[data-county]");
      if (b) chooseCounty(b.dataset.county);
    });

    const input = $("input");
    const grow = () => { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 160)}px`; };
    input.addEventListener("input", grow);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); }
    });
    $("composer").addEventListener("submit", (e) => {
      e.preventDefault();
      const v = input.value;
      if (!v.trim() || S.running) return;
      input.value = "";
      grow();
      send(v);
    });
    $("new-chat").onclick = resetChat;
    $("detail-close").onclick = () => { S.selected = null; renderDetail(); M.drawOutlines(); M.drawPlan(); M.drawParking(null); };
    $("toggle-clinics").onchange = () => M.drawClinics();
    document.addEventListener("click", (e) => {
      const chip = e.target.closest("[data-geo]");
      if (chip) selectTract(chip.dataset.geo);
    });

    try {
      const r = await fetch("counties/index.json");
      if (r.ok) COUNTY_LIST = await r.json();
    } catch { /* single-county fallback */ }

    // The session is created on the first message, with the county chosen by then.
    const saved = store.get("hvp.session");
    let restored = false;
    if (saved) {
      try { await restore(saved); restored = true; setConn(true); } catch (e) {
        if (e.status === 404) { store.del("hvp.session"); S.sessionId = null; }
      }
    }
    if (!restored) {
      try { await api("/list-apps"); setConn(true); } catch (e) { setConn(false, e.message); }
    }
    if (!restored) await setCounty(store.get("hvp.county") || DEFAULT_FIPS);
    M.init();
  }

  boot();
})();
