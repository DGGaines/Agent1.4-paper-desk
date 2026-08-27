(function () {
  /* Desk reader. Python owns /api/state. One clock per widget — CLOCKS.txt. */
  const $ = (id) => document.getElementById(id);
  const STRAT = { donchian_breakout: "Donchian", capital: "Capital", none: "—" };
  const REGIME = { trend: 1, range: 1, squeeze: 1, risk_off: 1 };
  const ACTION = { hold: 1, buy: 1, sell: 1, skip: 1 };
  const MACRO_NAMES = ["DOW", "GOLD", "SILVER", "OIL", "USD"];
  const MOVER_ORDER = ["BTC", "XRP", "XLM", "HBAR", "DOGE"];
  const PIT_CORE = ["BTC", "ETH", "XRP", "XLM", "HBAR"];
  const PIT_PUMPS = 6;
  const PIT_SKIP = {
    USD: 1, USDT: 1, USDC: 1, DAI: 1, TUSD: 1, FDUSD: 1, USDP: 1, GUSD: 1,
    PYUSD: 1, USDS: 1, BUSD: 1, FRAX: 1, LUSD: 1, USDE: 1, USD1: 1, RLUSD: 1,
    EUR: 1, GBP: 1, AUD: 1, CAD: 1, JPY: 1,
  };
  const PIT_SPD = 12;

  let hbBase = null;
  let udBase = null;
  let lastScanSeen = null;
  let prevMids = {};
  let prevNewestTs = null;
  let sparkState = { values: null, lastScan: null, asOf: null, fetchedAt: 0 };
  let ledgerPx = {};
  let histPx = {};
  let cubePx = {};
  let macroPx = {};
  let heldIds = new Set();
  let xMoney = null;
  let lastState = null;
  const UD_KEY = "agent1.ud";

  function moneyDelta(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    const digits = (n !== 0 && Math.abs(n) < 0.01) ? 4 : 2;
    const abs = Math.abs(n).toLocaleString("en-US", {
      style: "currency", currency: "USD",
      minimumFractionDigits: digits, maximumFractionDigits: digits,
    });
    if (n > 0) return "+" + abs;
    if (n < 0) return "-" + abs;
    return abs;
  }
  function dollarFromPct(price, chg) {
    if (price == null || chg == null || chg <= -0.999999) return null;
    return price - price / (1 + chg);
  }
  function money(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    return n.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function moneyWhole(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    return n.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 0, maximumFractionDigits: 0 });
  }
  function moneyRoll(n, digits) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    return n.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: digits, maximumFractionDigits: digits });
  }
  function px(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    const d = Math.abs(n) >= 100 ? 1 : Math.abs(n) >= 1 ? 2 : 3;
    return n.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function tapePx(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    const d = Math.abs(n) >= 1000 ? 1 : Math.abs(n) >= 1 ? 2 : 5;
    return n.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function pct(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    return (n > 0 ? "+" : "") + (n * 100).toFixed(2) + "%";
  }
  function qtyFmt(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "—";
    if (n === 0) return "0";
    const d = Math.abs(n) >= 1000 ? 2 : Math.abs(n) >= 1 ? 4 : 8;
    return n.toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: d });
  }
  function cls(n) {
    if (typeof n !== "number" || !Number.isFinite(n)) return "";
    if (n > 0) return "up";
    if (n < 0) return "down";
    return "";
  }
  function parseTs(v) {
    if (!v) return null;
    const s = String(v).trim();
    let d = new Date(s);
    if (!Number.isNaN(d.getTime())) return d;
    const m = s.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\s*UTC)?$/i);
    if (m) {
      d = new Date(m[1] + "T" + m[2] + "Z");
      if (!Number.isNaN(d.getTime())) return d;
    }
    return null;
  }
  function eventWhen(s) {
    const t = String(s || "").trim();
    if (!t || t === "—" || t === "–" || t === "-") return "—";
    const m = t.match(/(\d{4}-\d{2}-\d{2})/);
    return m ? m[1] : t;
  }
  function lastSweepText(s) {
    const t = String(s || "").trim();
    if (!t || t === "—" || t === "–" || t === "-") return "$0.00";
    const m = t.match(/\$([\d,]+\.\d{2})/);
    return m ? "$" + m[1] : eventWhen(t);
  }
  function chicagoTime(v) {
    const d = parseTs(v);
    if (!d) return "—";
    return d.toLocaleTimeString("en-US", { timeZone: "America/Chicago", hour: "numeric", minute: "2-digit" });
  }
  function regClass(r) {
    const k = String(r || "").toLowerCase().replace(/\s+/g, "_");
    return REGIME[k] ? "reg-" + k : "";
  }
  function actClass(a) {
    const k = String(a || "").toLowerCase();
    return ACTION[k] ? "act act-" + k : "act act-hold";
  }
  function scanClass(r) {
    const k = String(r || "").toLowerCase().replace(/\s+/g, "_");
    return REGIME[k] ? "scan-" + k : "";
  }
  function seatClass(n) {
    const c = cls(n);
    if (c === "up") return "seat-up";
    if (c === "down") return "seat-down";
    return "seat-flat";
  }
  function tickerBase(sym) {
    return String(sym || "").split("/")[0].toUpperCase();
  }
  function isJailed(s, symbol) {
    const inmates = (s && s.crypto_jail && s.crypto_jail.inmates) || [];
    const sym = String(symbol || "").toUpperCase();
    const base = tickerBase(sym);
    for (let i = 0; i < inmates.length; i++) {
      const row = inmates[i] || {};
      const js = String(row.symbol || "").toUpperCase();
      const ja = String(row.asset || "").toUpperCase();
      if (js && (sym === js || base === tickerBase(js))) return true;
      if (ja && base === ja) return true;
    }
    return false;
  }
  function cubeOf(s, base) {
    const tape = s && s.cube_tape;
    if (!tape || !base) return {};
    return tape[base] || {};
  }
  function printOf(s, base) {
    const y = cubeOf(s, String(base || "").toUpperCase());
    const last = (typeof y.price === "number" && isFinite(y.price) && y.price > 0) ? y.price : null;
    const chg = (typeof y.change_pct === "number" && isFinite(y.change_pct)) ? y.change_pct : null;
    const spark = (y.spark && y.spark.length >= 2) ? y.spark : [];
    const usd = (typeof y.change_usd === "number" && isFinite(y.change_usd)) ? y.change_usd : null;
    return { last: last, chg: chg, spark: spark, usd: usd };
  }
  function coinIcon(symbol) {
    if (!symbol) return "";
    const raw = String(symbol).trim();
    if (!raw || raw.toUpperCase() === "PORTFOLIO") return "";
    const base = raw.split("/")[0].toLowerCase().replace(/[^a-z0-9]/g, "");
    if (!base || base === "portfolio") return "";
    const a = "https://cdn.jsdelivr.net/gh/spothq/cryptocurrency-icons@master/32/color/" + base + ".png";
    const b = "https://assets.coincap.io/assets/icons/" + base + "@2x.png";
    return '<img class="coin" src="' + a + '" alt="" data-fb="' + b + '" onerror="if(this.dataset.fb){this.src=this.dataset.fb;this.dataset.fb=\'\';}else{this.style.display=\'none\';}">';
  }
  function ageLabel(age) {
    if (age === null || age === undefined || Number.isNaN(age) || age < 0) return "—";
    return age < 90 ? Math.round(age) + "s" : Math.round(age / 60) + "m";
  }
  function clockNow() {
    const d = parseTs(sparkState.lastScan || sparkState.asOf);
    if (!d || !sparkState.fetchedAt) return new Date();
    return new Date(d.getTime() + (Date.now() - sparkState.fetchedAt));
  }
  function playheadFrac() {
    const t = clockNow();
    return (t.getUTCSeconds() + t.getUTCMilliseconds() / 1000) / 60;
  }
  function spark(el, values, color, withHead) {
    if (!el) return;
    const w = el.viewBox.baseVal.width || 240;
    const h = el.viewBox.baseVal.height || 88;
    if (!values || values.length < 2) {
      el.innerHTML = "";
      return;
    }
    const min = Math.min.apply(null, values);
    const max = Math.max.apply(null, values);
    const span = max - min || 1;
    const pts = values.map(function (v, i) {
      const x = (i / (values.length - 1)) * (w - 4) + 2;
      const y = h - 4 - ((v - min) / span) * (h - 8);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
    let svg = '<polyline fill="none" stroke="' + color + '" stroke-width="1.4" points="' + pts + '"/>';
    if (withHead) {
      const x = (playheadFrac() * (w - 4) + 2).toFixed(1);
      svg += '<line class="playhead" x1="' + x + '" y1="0" x2="' + x + '" y2="' + h + '"/>';
    }
    el.innerHTML = svg;
  }
  function clockHms(s) {
    if (typeof s !== "number" || !Number.isFinite(s) || s < 0) return "—";
    const n = Math.floor(s);
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const sec = n % 60;
    function pad(x) { return (x < 10 ? "0" : "") + x; }
    return pad(h) + ":" + pad(m) + ":" + pad(sec);
  }
  function paintHb() {
    if (!hbBase) return;
    if (!(hbBase.age >= 0)) {
      $("hb-age").textContent = "OFF";
      $("hb-dot").className = "dot stale-dot";
      return;
    }
    const age = hbBase.age + (Date.now() - hbBase.at) / 1000;
    $("hb-age").textContent = ageLabel(age);
    $("hb-dot").className = "dot" + (hbBase.stale ? " stale-dot" : "");
  }
  function paintUd() {
    const upEl = $("up-timer");
    const downEl = $("down-timer");
    if (!upEl || !downEl || !udBase) return;
    const elapsed = (Date.now() - udBase.at) / 1000;
    let up = udBase.up;
    let down = udBase.down;
    if (udBase.live) up += elapsed;
    else down += elapsed;
    upEl.textContent = clockHms(up);
    downEl.textContent = clockHms(down);
    const upBox = upEl.closest(".ud");
    const downBox = downEl.closest(".ud");
    if (upBox) upBox.className = "ud up" + (udBase.live ? "" : " frozen");
    if (downBox) downBox.className = "ud down" + (udBase.live ? " frozen" : "");
  }
  function loadUd() {
    try {
      const raw = localStorage.getItem(UD_KEY);
      if (!raw) return null;
      const o = JSON.parse(raw);
      if (!o || typeof o.up !== "number" || typeof o.at !== "number") return null;
      return {
        up: o.up,
        down: typeof o.down === "number" ? o.down : 0,
        live: o.live !== false,
        at: o.at,
      };
    } catch (err) {
      return null;
    }
  }
  function saveUd() {
    if (!udBase) return;
    try { localStorage.setItem(UD_KEY, JSON.stringify(udBase)); } catch (err) { /* quota / private */ }
  }
  function paintPlayhead() {
    const el = $("equity-spark");
    if (!el || !sparkState.values) return;
    spark(el, sparkState.values, "#e8b86d", true);
  }
  function kickSweep(id) {
    const bar = $(id);
    if (!bar) return;
    bar.classList.remove("run");
    void bar.offsetWidth;
    bar.classList.add("run");
  }
  function restartSweep() {
    kickSweep("scan-sweep");
    kickSweep("hist-sweep");
  }

  function render(s) {
    lastState = s;
    $("stale").hidden = !s.stale;
    $("mode-line").textContent = (s.mode || "paper").toUpperCase()
      + (String(s.mode || "paper").toLowerCase() === "paper" ? " • NO QUEUE" : "")
      + " • KRAKEN REHEARSAL • " + (s.timeframe || "1d").toUpperCase();
    $("equity").textContent = money(s.flatten_equity);
    const eqFlag = $("equity-flag");
    if (eqFlag) {
      eqFlag.textContent = s.flatten_complete === false ? "INCOMPLETE — seats without a mark count $0" : "";
    }
    $("equity").title = s.flatten_complete === false
      ? "incomplete — unmarked seats counted $0, last spark not reused"
      : "";
    $("equity").className = "big-num " + cls(s.day_pnl);
    // Day P&L is equity minus this morning. When a seat has no mark that
    // equity is short a leg, so the difference is a loss that did not happen.
    // Say so instead of printing it — the equity box already flags the cause.
    const bookOk = s.flatten_complete !== false;
    const dayUsd = $("day-usd");
    dayUsd.textContent = bookOk ? money(s.day_pnl) : "—";
    dayUsd.className = "mid-num " + (bookOk ? cls(s.day_pnl) : "muted");
    dayUsd.title = bookOk ? "" : "incomplete book — a seat has no mark";
    const day = $("day-pnl");
    day.textContent = bookOk ? pct(s.day_pnl_pct) : "incomplete";
    day.className = "mid-num " + (bookOk ? cls(s.day_pnl) : "muted");
    day.title = bookOk ? "" : "incomplete book — a seat has no mark";

    hbBase = { age: s.heartbeat_age_s, at: Date.now(), stale: !!s.stale };
    paintHb();
    udBase = {
      up: Number(s.uptime_s) || 0,
      down: Number(s.downtime_s) || 0,
      live: s.uptime_live !== false && !s.stale,
      at: Date.now(),
    };
    saveUd();
    paintUd();

    sparkState = { values: s.equity_spark, lastScan: s.last_scan, asOf: s.as_of, fetchedAt: Date.now() };
    paintPlayhead();

    const rk = String(s.btc_regime || "").toLowerCase().replace(/\s+/g, "_");
    document.body.className = REGIME[rk] ? "reg-" + rk : "";
    const strip = $("scan-strip");
    const stale = !!s.stale;
    const sc = scanClass(s.btc_regime);
    strip.className = "scan" + (stale ? " stale-scan" : "") + (sc ? " " + sc : "");
    $("scan-label").textContent = stale ? "STALE" : "SCANNING";
    const n = s.universe_n;
    const pass = chicagoTime(s.last_scan || s.as_of);
    $("scan-meta").textContent = (n === null || n === undefined ? "—" : String(n) + " PAIRS") + " · LAST PASS " + pass;
    const chip = $("scan-regime");
    chip.textContent = String(s.btc_regime || "").toUpperCase() || "—";
    chip.className = "regime-chip " + regClass(s.btc_regime);
    const reason = s.btc_regime_reason || "";
    const reasonEl = $("scan-reason");
    reasonEl.textContent = reason;
    reasonEl.title = reason;
    if (lastScanSeen === null) {
      lastScanSeen = s.last_scan || "";
    } else if (s.last_scan && s.last_scan !== lastScanSeen) {
      lastScanSeen = s.last_scan;
      restartSweep();
    }

    paintWatches(s);
    paintFunding(s);
    paintSeats(s, stale, n, pass);
    paintDecisions(s);
    paintVenues(s);
    paintTreasury(s);
    paintHeld(s.seats || []);
    paintLedger(s.ledger);
    syncPit(s);
    paintMarkets(s);
    paintCubes(s);
    paintHistorian(s);
    paintCosts(s);
    paintXMoney(s.x_money);
    paintJail(s.crypto_jail);
    syncJail(s.crypto_jail);
    linePitBottoms();
  }

  function linePitBottoms() {
    const pit = $("coin-pit");
    const jail = $("x-pit");
    if (!pit || !jail) return;
    const j = jail.getBoundingClientRect();
    const top = pit.getBoundingClientRect().top;
    const h = Math.round(j.bottom - top);
    if (h < 64) return;
    pit.style.height = h + "px";
  }

  function paintWatches(s) {
    const wbox = $("watches");
    wbox.innerHTML = "";
    const nextMids = {};
    (s.watches || []).forEach(function (w) {
      const row = document.createElement("div");
      const p = printOf(s, tickerBase(w.symbol));
      const prev = prevMids[w.symbol];
      let flash = "";
      if (prev !== undefined && p.last != null && p.last !== prev) flash = p.last > prev ? " flash-up" : " flash-down";
      row.className = "watch" + flash;
      row.innerHTML =
        '<div class="watch-pair">' + coinIcon(w.symbol) + '<span class="watch-sym">' + tickerBase(w.symbol) + "</span></div>" +
        '<div class="watch-px">' + px(p.last) + "</div>" +
        '<div class="watch-chg ' + cls(p.chg) + '">' + pct(p.chg) + "</div>";
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "mini");
      svg.setAttribute("viewBox", "0 0 56 18");
      const tone = cls(p.chg);
      spark(svg, p.spark, tone === "down" ? "#ff5d6c" : tone === "up" ? "#3dd68c" : "#e8b86d", false);
      row.appendChild(svg);
      wbox.appendChild(row);
      nextMids[w.symbol] = p.last;
    });
    prevMids = nextMids;
    if (!(s.watches || []).length) {
      wbox.innerHTML = '<div class="empty"><div class="empty-kicker">MARKS</div><p>no public marks yet</p></div>';
    }
  }

  function paintFunding(s) {
    const fund = $("funding");
    if (s.funding_rate == null) {
      fund.textContent = "—";
      fund.className = "mid-num";
    } else {
      const shown = pct(s.funding_rate);
      fund.textContent = shown;
      const flat = shown === "0.00%" || shown === "+0.00%" || shown === "-0.00%";
      fund.className = "mid-num" + (flat ? "" : " " + cls(s.funding_rate));
    }
  }

  function paintSeats(s, stale, n, pass) {
    const body = $("seats-body");
    body.innerHTML = "";
    const seats = s.seats || [];
    $("seats-empty").hidden = seats.length > 0;
    $("seat-count").textContent = seats.length ? seats.length + " OPEN" : "";
    $("seats-empty-kicker").textContent = stale ? "STALE" : "SCANNING";
    $("seats-empty-copy").textContent = n === 0
      ? ("Marks are thin. Last pass " + pass + ". No seat is open.")
      : ("SCANNING · " + (n || 0) + " pairs · door held. Last pass " + pass + ". No seat cleared the buy rule.");
    seats.forEach(function (row) {
      const p = printOf(s, tickerBase(row.symbol));
      const tr = document.createElement("tr");
      tr.className = seatClass(row.pnl_pct);
      tr.innerHTML =
        '<td class="pair">' + coinIcon(row.symbol) + row.symbol + "</td>" +
        '<td class="strat">' + (STRAT[row.strategy] || row.strategy) + "</td>" +
        '<td class="num">' + px(row.entry) + "</td>" +
        '<td class="num">' + px(p.last) + "</td>" +
        '<td class="num ' + cls(row.pnl_pct) + '">' + pct(row.pnl_pct) + "</td>" +
        '<td class="cost-ticket">fee ' + money(row.cost_fee_usd) +
        " · spread " + money(row.cost_spread_usd) +
        '<div class="tax">if live tax ' + money(row.if_live_tax_usd) + "</div></td>";
      body.appendChild(tr);
    });
  }

  function paintDecisions(s) {
    const log = $("decisions");
    log.innerHTML = "";
    const decs = (s.decisions || []).filter(function (d) {
      return d && d.symbol && String(d.symbol).toUpperCase() !== "PORTFOLIO";
    }).slice(0, 18);
    const archived = Number(s.decisions_archived) || 0;
    const sub = $("decisions-sub");
    if (sub) {
      sub.textContent = archived > 0 ? (decs.length + " LIVE · " + archived + " ARCHIVED") : "ENGLISH";
      sub.title = archived > 0 ? "older lines in data/paper/archive/decisions.txt" : "";
    }
    $("decisions-empty").hidden = decs.length > 0;
    decs.forEach(function (d, i) {
      const li = document.createElement("li");
      if (i === 0 && prevNewestTs !== null && d.ts !== prevNewestTs) li.className = "fresh";
      const act = String(d.action || "").toUpperCase() || "HOLD";
      li.innerHTML =
        '<span class="ts">' + d.ts + "</span>" +
        '<span class="body"><span class="' + actClass(d.action) + '">' + act + "</span>" +
        coinIcon(d.symbol) + '<span class="sym">' + d.symbol + "</span> — " +
        d.reason + "</span>";
      log.appendChild(li);
    });
    if (decs.length) prevNewestTs = decs[0].ts;
  }

  function paintVenues(s) {
    const vbox = $("venues");
    vbox.innerHTML = "";
    (s.venues || []).forEach(function (v) {
      const live = v.alive && !v.blacklisted;
      const el = document.createElement("div");
      el.className = "venue " + (live ? "live" : "off");
      el.innerHTML = '<span class="pip"></span>' + String(v.name).toUpperCase() +
        '<span class="tag">' + (v.blacklisted ? "OFF" : live ? "LIVE" : "OFF") + "</span>";
      vbox.appendChild(el);
    });
    const halt = s.halted ? "HALT ON" : "HALT OFF";
    const preserve = s.preserve ? " • PRESERVE" : "";
    const sit = s.sit_underwater ? " • SIT" : "";
    const stopped = s.deep_stopped ? " • STOPPED — NEEDS A HUMAN" : "";
    $("foot-stats").textContent =
      s.seats_total + " SEATS • " + s.seats_open + " OPEN • RESERVE " + money(s.reserve_usd) +
      " • " + halt + preserve + sit + stopped;
  }

  function paintTreasury(s) {
    const tr = s.treasury || {};
    $("t-alloc").textContent = money(tr.allocated);
    $("t-cash").textContent = money(tr.cash);
    $("t-reserve").textContent = (typeof tr.reserve === "number" && Number.isFinite(tr.reserve))
      ? moneyWhole(tr.reserve)
      : money(tr.reserve);
    $("t-seats").textContent = money(tr.in_seats);
    $("t-seats").className = "t-num" + (Number(tr.in_seats) > 0 ? " up" : "");
    $("t-sweep").textContent = money(tr.sweepable);
    $("t-last-dep").textContent = eventWhen(tr.last_deposit);
    $("t-last-swp").textContent = lastSweepText(tr.last_sweep);
    const rung = $("t-rung");
    if (rung) {
      const got = Number(tr.rung_progress);
      const goal = Number(tr.rung_goal) || 1000;
      const gotTxt = Number.isFinite(got) ? moneyWhole(got) : "$0";
      rung.textContent = gotTxt + " of " + moneyWhole(goal);
      rung.title = tr.rung_note || "";
      if (tr.rung_note && (tr.rung_ready || String(tr.rung_note).indexOf("rung earned") >= 0 || String(tr.rung_note).indexOf("need $500") >= 0)) {
        rung.textContent = String(tr.rung_note);
      }
    }
    const banked = $("t-banked");
    if (banked) banked.textContent = money(tr.banked);
    const seed = $("t-banner-seed");
    if (seed) {
      const eq = Number(s.starting_equity);
      seed.textContent = Number.isFinite(eq) ? moneyWhole(eq) : "$5,000";
    }
  }

  function paintCosts(s) {
    const costs = s.costs || {};
    const law = $("costs-law");
    if (law) {
      law.textContent = costs.law_line ||
        "80 bps in · 80 bps out · 1.60% round trip · if-live tax on wins · not a 1040";
    }
    const empty = $("costs-empty");
    empty.textContent = costs.empty_line || "$0.00 fees · $0.00 spread · $0.00 if-live tax — no fills yet";
    empty.hidden = !costs.empty;
    const grid = $("costs-grid");
    if (grid) grid.hidden = false;
    fillCost("c-td", costs.today);
    fillCost("c-all", costs.since_seed);
    fillCost("c-un", costs.unrealized);
  }

  function fillCost(prefix, w) {
    if (!w) return;
    const set = function (id, val, isPnl) {
      const el = $(id);
      if (!el) return;
      el.textContent = money(val);
      if (isPnl) el.className = "pnl-num " + cls(val);
    };
    set(prefix + "-fees", w.fees_usd, false);
    set(prefix + "-slip", w.slip_usd, false);
    set(prefix + "-tax", w.if_live_tax_usd, false);
    set(prefix + "-gross", w.gross_realized_pnl, false);
    set(prefix + "-netfs", w.net_after_fees_slip, true);
    set(prefix + "-nett", w.net_after_if_live_tax, true);
    const tax = $(prefix + "-tax");
    if (tax) tax.className = "cost-num";
    const gross = $(prefix + "-gross");
    if (gross) gross.className = "cost-num muted";
  }

  function paintLedger(L) {
    const box = $("ledger");
    const rows = $("ledger-rows");
    const total = $("ledger-total");
    const note = $("ledger-note");
    const pnl = $("ledger-pnl");
    const pnlPct = $("ledger-pnl-pct");
    const moversBox = $("ledger-movers");
    if (!box || !rows) return;
    if (!L || !L.configured) {
      box.className = "ledger unconfigured";
      rows.innerHTML = "";
      if (moversBox) moversBox.innerHTML = "";
      if (total) total.textContent = "—";
      if (pnl) { pnl.textContent = "—"; pnl.className = "t-num"; }
      if (pnlPct) { pnlPct.textContent = "—"; pnlPct.className = "t-num"; }
      if (note) note.textContent = (L && L.note) || "cold · scroll";
      return;
    }
    const live = (L.holdings || []).some(function (h) { return h.px != null || h.usd != null; });
    box.className = "ledger" + (live ? " live" : "");
    const list = (L.holdings || []).slice().sort(function (a, b) {
      if (a.asset === "BTC" && b.asset !== "BTC") return -1;
      if (b.asset === "BTC" && a.asset !== "BTC") return 1;
      return (Number(b.usd) || 0) - (Number(a.usd) || 0);
    });
    const seen = {};
    list.forEach(function (h) {
      const asset = h.asset || "";
      seen[asset] = true;
      let el = rows.querySelector('[data-asset="' + asset + '"]');
      if (!el) {
        el = document.createElement("div");
        el.dataset.asset = asset;
        rows.appendChild(el);
      }
      if (!el.querySelector(".qty")) {
        el.innerHTML = '<span class="asset-col"><span class="asset"></span><span class="qty"></span></span><span class="usd"></span><span class="chg"></span>';
      }
      const tot = L.total_usd;
      const portion = (typeof tot === "number" && tot > 0 && typeof h.usd === "number") ? (h.usd / tot) : null;
      const tone = cls(h.change_pct);
      const prev = ledgerPx[asset];
      let flash = "";
      if (h.usd != null && prev != null && h.usd !== prev) flash = h.usd > prev ? " flash-up" : " flash-down";
      el.className = "ledger-row" + (tone ? " " + tone : "") + flash;
      el.querySelector(".asset").textContent = asset;
      el.querySelector(".qty").textContent = portion == null
        ? qtyFmt(h.qty)
        : (qtyFmt(h.qty) + " · " + (portion * 100).toFixed(portion >= 0.1 ? 1 : 2) + "%");
      el.querySelector(".usd").textContent = h.usd == null ? "—" : money(h.usd);
      el.querySelector(".chg").textContent = pct(h.change_pct);
      el.title = qtyFmt(h.qty) + " " + asset + " · 24h";
      if (h.usd != null) ledgerPx[asset] = h.usd;
    });
    Array.prototype.slice.call(rows.children).forEach(function (el) {
      if (!seen[el.dataset.asset]) rows.removeChild(el);
    });
    list.forEach(function (h) {
      const el = rows.querySelector('[data-asset="' + h.asset + '"]');
      if (el) rows.appendChild(el);
    });
    if (total) {
      const liveUsd = L.total_usd;
      const day = (typeof L.change_pct === "number" && isFinite(L.change_pct)) ? L.change_pct : null;
      const dayUsd = (typeof L.day_usd === "number" && isFinite(L.day_usd)) ? L.day_usd : null;
      const tone = cls(day);
      total.textContent = liveUsd == null ? "—" : money(liveUsd);
      total.className = "t-num x-bal" + (tone ? " " + tone : "");
      const row = total.closest(".ledger-total-row");
      if (row) row.className = "x-cell ledger-total-row" + (tone ? " " + tone : "");
      if (pnl) {
        pnl.textContent = dayUsd == null ? "—" : moneyDelta(dayUsd);
        pnl.className = "t-num" + (tone ? " " + tone : "");
        pnl.title = "24h dollar move";
      }
      if (pnlPct) {
        pnlPct.textContent = pct(day);
        pnlPct.className = "t-num" + (tone ? " " + tone : "");
        pnlPct.title = "24h · (now − 24h ago) / 24h ago";
      }
      const pnlRow = pnl && pnl.closest(".ledger-pnl-row");
      if (pnlRow) pnlRow.className = "x-cell ledger-pnl-row" + (tone ? " " + tone : "");
    }
    if (moversBox) {
      const by = {};
      (L.holdings || []).forEach(function (h) { if (h && h.asset) by[h.asset] = h; });
      (L.movers || []).forEach(function (h) { if (h && h.asset) by[h.asset] = Object.assign({}, by[h.asset] || {}, h); });
      const movers = MOVER_ORDER.map(function (a) { return by[a]; }).filter(Boolean);
      const seenM = {};
      movers.forEach(function (h) {
        const asset = h.asset;
        seenM[asset] = true;
        let el = moversBox.querySelector('[data-mover="' + asset + '"]');
        if (!el) {
          el = document.createElement("div");
          el.dataset.mover = asset;
          moversBox.appendChild(el);
        }
        if (!el.querySelector(".px")) {
          el.innerHTML = '<span class="asset"></span><span class="px"></span><span class="usd"></span>';
        }
        const d = (typeof h.day_usd === "number") ? h.day_usd : null;
        const tone = cls(d);
        el.className = "ledger-mover" + (tone ? " " + tone : "");
        el.querySelector(".asset").textContent = asset;
        const price = (typeof h.px === "number") ? h.px
          : ((typeof h.usd === "number" && typeof h.qty === "number" && h.qty) ? h.usd / h.qty : null);
        el.querySelector(".px").textContent = tapePx(price);
        el.querySelector(".usd").textContent = moneyDelta(d);
      });
      Array.prototype.slice.call(moversBox.children).forEach(function (el) {
        if (!seenM[el.dataset.mover]) moversBox.removeChild(el);
      });
      movers.forEach(function (h) {
        const el = moversBox.querySelector('[data-mover="' + h.asset + '"]');
        if (el) moversBox.appendChild(el);
      });
    }
    if (note) note.textContent = L.note ? ("qty snapshot · " + L.note) : "qty snapshot · cold · scroll";
  }

  function paintHeld(seats) {
    const dock = $("held-bubbles");
    if (!dock) return;
    const now = new Set();
    (seats || []).forEach(function (row) {
      const sym = row.symbol;
      if (!sym) return;
      now.add(sym);
      if (heldIds.has(sym)) return;
      const b = document.createElement("span");
      b.className = "held-bubble in";
      b.dataset.sym = sym;
      b.title = sym;
      b.innerHTML = coinIcon(sym);
      dock.appendChild(b);
      requestAnimationFrame(function () { b.classList.remove("in"); });
    });
    Array.prototype.forEach.call(dock.querySelectorAll(".held-bubble"), function (b) {
      if (now.has(b.dataset.sym)) return;
      b.classList.add("out");
      setTimeout(function () { if (b.parentNode) b.parentNode.removeChild(b); }, 320);
    });
    heldIds = now;
  }

  function paintHistorian(s) {
    const story = $("hist-story");
    const tape = $("hist-tape");
    if (!story || !tape) return;
    const pass = chicagoTime(s.last_scan || s.as_of);
    story.innerHTML = '<span class="regime-chip ' + regClass(s.btc_regime) + '">' +
      (String(s.btc_regime || "").toUpperCase() || "—") + "</span>" +
      '<span class="hist-reason"></span><span class="hist-pass">LAST PASS ' + pass + "</span>";
    story.querySelector(".hist-reason").textContent = s.btc_regime_reason || "waiting on the tape";

    const items = [];
    const seen = {};
    const seenBase = {};
    (s.seats || []).forEach(function (row) {
      if (!row.symbol || seen[row.symbol]) return;
      seen[row.symbol] = true;
      seenBase[tickerBase(row.symbol)] = true;
      const y = printOf(s, tickerBase(row.symbol));
      items.push({
        symbol: row.symbol,
        mark: y.last,
        chg: y.chg,
        held: true,
      });
    });
    (s.watches || []).forEach(function (w) {
      if (!w.symbol || seen[w.symbol] || seenBase[tickerBase(w.symbol)] || isJailed(s, w.symbol)) return;
      seen[w.symbol] = true;
      seenBase[tickerBase(w.symbol)] = true;
      const y = printOf(s, tickerBase(w.symbol));
      items.push({
        symbol: w.symbol,
        mark: y.last,
        chg: y.chg,
        held: false,
      });
    });
    let extra = 0;
    (s.decisions || []).forEach(function (d) {
      if (extra >= 6) return;
      if (!d.symbol || String(d.symbol).toUpperCase() === "PORTFOLIO") return;
      if (isJailed(s, d.symbol)) return;
      if (seen[d.symbol] || seenBase[tickerBase(d.symbol)]) return;
      seen[d.symbol] = true;
      extra += 1;
      items.push({ symbol: d.symbol, mark: null, chg: null, held: false, act: d.action });
    });
    const ids = items.map(function (it) { return it.symbol + ":" + (it.act || (it.held ? "H" : "W")); }).join("|");
    if (tape.dataset.ids !== ids) {
      tape.dataset.ids = ids;
      tape.innerHTML = "";
      function addChip(it) {
        const chip = document.createElement("span");
        chip.className = "hist-chip" + (it.held ? " held" : "");
        chip.dataset.key = it.symbol + ":" + (it.act || (it.held ? "H" : "W"));
        let extra = "";
        if (it.act) extra = '<span class="' + actClass(it.act) + '">' + String(it.act).toUpperCase() + "</span>";
        else extra = '<span class="hist-px">' + px(it.mark) + "</span>" +
          (it.chg == null ? "" : '<span class="hist-chg ' + cls(it.chg) + '">' + pct(it.chg) + "</span>");
        chip.innerHTML = coinIcon(it.symbol) + '<span class="hist-sym">' + it.symbol + "</span>" + extra;
        tape.appendChild(chip);
      }
      items.forEach(addChip);
      items.forEach(addChip);
    } else {
      items.forEach(function (it) {
        const key = it.symbol + ":" + (it.act || (it.held ? "H" : "W"));
        const prev = histPx[key];
        const flash = (prev !== undefined && it.mark != null && it.mark !== prev)
          ? (it.mark > prev ? " flash-up" : " flash-down") : "";
        Array.prototype.forEach.call(tape.querySelectorAll('[data-key="' + key + '"]'), function (chip) {
          chip.className = "hist-chip" + (it.held ? " held" : "") + flash;
          const p = chip.querySelector(".hist-px");
          const c = chip.querySelector(".hist-chg");
          if (p) p.textContent = px(it.mark);
          if (c && it.chg != null) {
            c.textContent = pct(it.chg);
            c.className = "hist-chg " + cls(it.chg);
          }
        });
      });
    }
    items.forEach(function (it) {
      histPx[it.symbol + ":" + (it.act || (it.held ? "H" : "W"))] = it.mark;
    });
  }

  function heldSeats(s) {
    const out = [];
    const seen = {};
    (s.seats || []).forEach(function (r) {
      const b = tickerBase(r.symbol);
      if (!b || seen[b]) return;
      const q = String(r.symbol || "").split("/")[1] || "";
      seen[b] = true;
      out.push({ base: b, symbol: r.symbol, quote: q, mark: r.mark, change_pct: r.change_pct });
    });
    return out;
  }

  function paintOneHeldCube(cube, seat, s) {
    const pick = seat.base;
    const y = printOf(s, pick);
    const mid = y.last;
    const chg = y.chg;
    const usd = y.usd != null ? y.usd : dollarFromPct(mid, chg);
    const line = y.spark;
    const src = cubeOf(s, pick).source || ("Kraken · " + pick + "-USD · 24h");
    const status = y.feed_status || "";
    const prev = cubePx[pick];
    let flash = "";
    if (prev !== undefined && mid != null && mid !== prev) flash = mid > prev ? " flash-up" : " flash-down";
    const tone = cls(chg);
    let klass = "cube held";
    if (status === "stale") klass += " feed-stale";
    else if (status === "down") klass += " down";
    else klass += (tone ? " " + tone : "");
    cube.className = klass + flash;
    const nameEl = cube.querySelector(".cube-name");
    const iconEl = cube.querySelector(".cube-icon");
    const pxEl = cube.querySelector(".cube-px");
    if (!nameEl || !pxEl) return;
    nameEl.textContent = pick;
    if (iconEl) iconEl.innerHTML = coinIcon(pick);
    pxEl.textContent = mid == null ? (status === "down" ? "DOWN" : "—") : px(mid);
    const chEl = cube.querySelector(".cube-chg");
    if (chEl) {
      chEl.textContent = pct(chg);
      chEl.className = "cube-chg" + (tone ? " " + tone : "");
    }
    const usdEl = cube.querySelector(".cube-usd");
    if (usdEl) usdEl.textContent = moneyDelta(usd);
    const srcEl = cube.querySelector(".cube-src");
    if (srcEl) srcEl.textContent = src;
    const color = tone === "up" ? "#3dd68c" : tone === "down" ? "#ff5d6c" : "#e8b86d";
    spark(cube.querySelector(".cube-spark"), line, color, false);
    if (mid != null) cubePx[pick] = mid;
  }

  function paintCubes(s) {
    const row = $("cube-row");
    if (!row) return;
    const held = heldSeats(s);
    const ids = held.map(function (h) { return h.base; }).join("|");
    if (row.dataset.ids !== ids) {
      row.dataset.ids = ids;
      row.innerHTML = "";
      held.forEach(function (h) {
        const cube = document.createElement("div");
        cube.innerHTML = '<div class="cube-name">' + h.base + "</div>" +
          '<div class="cube-icon"></div>' +
          '<svg class="cube-spark" viewBox="0 0 108 36" preserveAspectRatio="none"></svg>' +
          '<div class="cube-px">—</div><div class="cube-chg"></div>' +
          '<div class="cube-usd"></div><div class="cube-src"></div>';
        paintOneHeldCube(cube, h, s);
        row.appendChild(cube);
      });
      return;
    }
    if (!held.length) return;
    Array.prototype.forEach.call(row.children, function (cube, i) {
      if (!held[i]) return;
      paintOneHeldCube(cube, held[i], s);
    });
  }

  function mpx(name, n) {
    if (n == null) return "—";
    const d = name === "SILVER" || name === "USD" ? 3 : 2;
    return n.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function cubeShell(name) {
    return '<div class="cube-name">' + name + "</div>" +
      '<svg class="cube-spark" viewBox="0 0 108 36" preserveAspectRatio="none"></svg>' +
      '<div class="cube-px">—</div><div class="cube-chg">—</div>' +
      '<div class="cube-usd">—</div><div class="cube-unit"></div>' +
      '<div class="cube-src"></div>';
  }
  function paintMarkets(s) {
    const box = $("market-row");
    if (!box) return;
    const rows = (s && s.macro) || [];
    const by = {};
    rows.forEach(function (r) { by[r.name] = r; });
    const venues = ((s && s.venues) || []).filter(function (v) {
      return v && v.name && !v.blacklisted;
    }).slice(0, 3);
    const ids = MACRO_NAMES.join("|") + "||" + venues.map(function (v) { return String(v.name).toLowerCase(); }).join("|");
    if (box.dataset.ids !== ids) {
      box.innerHTML = "";
      MACRO_NAMES.forEach(function (name) {
        const cube = document.createElement("div");
        cube.dataset.name = name;
        cube.innerHTML = cubeShell(name);
        box.appendChild(cube);
      });
      venues.forEach(function (v) {
        const cube = document.createElement("div");
        cube.dataset.venue = String(v.name).toLowerCase();
        cube.innerHTML = cubeShell(String(v.name).toUpperCase());
        box.appendChild(cube);
      });
      box.dataset.ids = ids;
    }
    Array.prototype.forEach.call(box.children, function (cube) {
      if (cube.dataset.venue) {
        const name = cube.dataset.venue;
        let v = null;
        venues.forEach(function (row) {
          if (String(row.name).toLowerCase() === name) v = row;
        });
        const price = v && v.price != null ? v.price : (v && v.btc);
        const chg = v && v.change_pct;
        cube.hidden = price == null;
        if (price == null) return;
        const usd = (v && v.change_usd != null) ? v.change_usd : dollarFromPct(price, chg);
        const status = (v && v.feed_status) || "";
        const alive = !!(v && v.alive && price != null);
        const tone = cls(chg);
        let klass = "cube venue";
        if (!alive && status === "stale") klass += " feed-stale";
        else if (!alive) klass += " down";
        else klass += (tone ? " " + tone : "") + (status ? " feed-" + status : "");
        cube.className = klass;
        cube.querySelector(".cube-px").textContent = price != null ? px(price) : (alive ? "—" : "DOWN");
        const chEl = cube.querySelector(".cube-chg");
        chEl.textContent = price != null ? pct(chg) : "no tape";
        chEl.className = "cube-chg" + (tone ? " " + tone : "");
        const usdEl = cube.querySelector(".cube-usd");
        if (usdEl) usdEl.textContent = alive ? moneyDelta(usd) : "—";
        const unit = cube.querySelector(".cube-unit");
        if (unit) unit.textContent = (v && v.quote) || "BTC";
        const src = cube.querySelector(".cube-src");
        if (src) src.textContent = (v && v.source) || (alive ? "last print" : "no tape");
        const color = tone === "up" ? "#3dd68c" : tone === "down" ? "#ff5d6c" : "#e8b86d";
        spark(cube.querySelector(".cube-spark"), (v && v.spark) || [], color, false);
        return;
      }
      const name = cube.dataset.name;
      const r = by[name] || {};
      const price = r.price;
      cube.hidden = price == null;
      if (price == null) return;
      const chg = r.change_pct;
      const usd = (r.change_usd != null) ? r.change_usd : dollarFromPct(price, chg);
      const prev = macroPx[name];
      let flash = "";
      if (prev !== undefined && price != null && price !== prev) flash = price > prev ? " flash-up" : " flash-down";
      const tone = cls(chg);
      const feed = r.feed_status ? " feed-" + r.feed_status : "";
      cube.className = "cube macro" + (tone ? " " + tone : "") + flash + feed;
      cube.querySelector(".cube-px").textContent = mpx(name, price);
      const chEl = cube.querySelector(".cube-chg");
      chEl.textContent = pct(chg);
      chEl.className = "cube-chg" + (tone ? " " + tone : "");
      const usdEl = cube.querySelector(".cube-usd");
      if (usdEl) usdEl.textContent = moneyDelta(usd);
      const unit = cube.querySelector(".cube-unit");
      if (unit) unit.textContent = r.unit || "";
      cube.querySelector(".cube-src").textContent = r.source || "";
      const color = tone === "up" ? "#3dd68c" : tone === "down" ? "#ff5d6c" : "#e8b86d";
      spark(cube.querySelector(".cube-spark"), r.spark || [], color, false);
      if (price != null) macroPx[name] = price;
    });
  }

  function windowAccrued(startUnix, asOfUnix, principal, apy) {
    const now = Date.now() / 1000;
    const begin = Math.max(startUnix || 0, asOfUnix || 0);
    return principal * apy * Math.max(0, now - begin) / (365 * 24 * 3600);
  }

  function paintXMoney(x) {
    xMoney = x || null;
    tickXMoney();
  }

  function tickXMoney() {
    const box = $("x-money");
    if (!box) return;
    const x = xMoney;
    const set = function (id, text, clsName) {
      const el = $(id);
      if (!el) return;
      el.textContent = text;
      if (clsName) el.className = clsName;
    };
    if (!x || !x.configured) {
      box.className = "x-money unconfigured";
      set("x-bal", "—", "t-num x-bal");
      set("x-hour", "—", "t-num up x-roll");
      set("x-today", "—", "t-num up x-roll");
      set("x-month", "—", "t-num up");
      set("x-life", "—", "t-num x-life");
      set("x-apy", x && x.apy ? ((x.apy * 100).toFixed(2) + "%") : "—", "t-num up");
      const note = $("x-note");
      if (note) note.textContent = (x && x.note) || "set x_money.json — agent does not log into X";
      return;
    }
    const principal = Number(x.principal_usd) || 0;
    const apy = Number(x.apy) || 0;
    const asOf = Number(x.as_of_unix) || 0;
    const daily = principal * apy / 365;
    const hourStart = Number(x.hour_start_unix) || 0;
    const dayStart = Number(x.day_start_unix) || 0;
    const now = Date.now() / 1000;
    const hour = windowAccrued(hourStart, asOf, principal, apy);
    const rolled = dayStart && (now - dayStart > 26 * 3600);
    const today = rolled ? Number(x.today_usd) : windowAccrued(dayStart, asOf, principal, apy);
    const apiToday = Number(x.today_usd);
    const apiMonth = Number(x.this_month_usd);
    const month = (Number.isFinite(apiMonth) && Number.isFinite(apiToday) && !rolled)
      ? (apiMonth - apiToday + today)
      : apiMonth;
    const lifetime = Number(x.lifetime_usd);
    const bal = Number(x.live_balance_usd);
    box.className = "x-money live";
    set("x-bal", money(Number.isFinite(bal) ? bal : principal), "t-num x-bal up");
    set("x-hour", moneyRoll(hour, 6), "t-num up x-roll");
    set("x-today", moneyRoll(today, 4), "t-num up x-roll");
    set("x-month", money(month), "t-num up");
    set("x-life", money(lifetime), "t-num x-life");
    set("x-apy", (apy * 100).toFixed(2) + "%", "t-num up");
    set("x-daily", money(daily), "t-num up");
    const note = $("x-note");
    if (note) note.textContent = x.note || "6% credited monthly · today rolls in at midnight · not an X login";
  }

  const coinImgs = {};
  const pits = [];
  let pitsLast = 0;
  let pitsRaf = 0;

  function coinUrls(asset) {
    const base = String(asset || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    return {
      a: "https://cdn.jsdelivr.net/gh/spothq/cryptocurrency-icons@master/32/color/" + base + ".png",
      b: "https://assets.coincap.io/assets/icons/" + base + "@2x.png",
    };
  }
  function loadCoinImg(asset) {
    if (coinImgs[asset]) return coinImgs[asset];
    const img = new Image();
    const urls = coinUrls(asset);
    img.dataset.fb = urls.b;
    img.onerror = function () {
      if (img.dataset.fb) { img.src = img.dataset.fb; img.dataset.fb = ""; }
    };
    img.src = urls.a;
    coinImgs[asset] = img;
    return img;
  }
  function makePit(boxId, canvasId, pad) {
    const p = {
      boxId: boxId, canvasId: canvasId, canvas: null, ctx: null, balls: [],
      w: 0, h: 0, dpr: 1, ro: null, pad: pad || 8, foam: false, drag: null, hover: null,
    };
    pits.push(p);
    return p;
  }
  const bagPit = makePit("coin-pit", "coin-pit-c", 8);
  bagPit.foam = true;
  const paperPit = makePit("x-pit", "x-pit-c", 20);
  paperPit.unseenY = 2;

  function hashName(name) {
    let hash = 0;
    const s = String(name);
    for (let k = 0; k < s.length; k++) hash = (hash * 33 + s.charCodeAt(k)) | 0;
    return hash;
  }
  function syncBalls(p, list) {
    if (!p.canvas) return;
    const keep = {};
    list.forEach(function (h) { keep[h.asset] = h; });
    p.balls = p.balls.filter(function (b) { return keep[b.asset]; });
    const have = {};
    p.balls.forEach(function (b) { have[b.asset] = b; });
    const W = p.w || 220;
    const H = p.h || 120;
    const viewW = p.vw || W;
    const viewH = p.vh || H;
    const tight = viewH < 140 || viewW < 280;
    const cap = Math.max(8, Math.min(tight ? 16 : 36, Math.min(W, H) * (tight ? 0.18 : 0.36)));
    list.forEach(function (h) {
      const portion = Number(h.portion) || 0;
      const r = Math.max(tight ? 8 : 10, Math.min(cap, (tight ? 8 : 12) + Math.sqrt(Math.max(0.02, portion)) * (tight ? 22 : 42)));
      const chg = (typeof h.chg === "number") ? h.chg : (typeof h.tone === "number" ? h.tone : 0);
      let b = have[h.asset];
      if (!b) {
        const hash = hashName(h.asset);
        const ang = (Math.abs(hash >> 8) % 360) * Math.PI / 180;
        const jitter = 0.72 + (Math.abs(hash) % 17) / 50;
        b = {
          asset: h.asset,
          x: r + Math.random() * Math.max(8, W - 2 * r),
          y: r + Math.random() * Math.max(8, H - 2 * r),
          vx: Math.cos(ang) * PIT_SPD * jitter,
          vy: Math.sin(ang) * PIT_SPD * jitter,
          spd: PIT_SPD * jitter,
          r: r,
          img: loadCoinImg(h.asset),
          tone: chg,
          chg: chg,
          hash: hash,
        };
        p.balls.push(b);
      }
      b.r = r;
      b.spd = PIT_SPD * (0.72 + (Math.abs(b.hash || 0) % 17) / 50);
      b.tone = chg;
      b.chg = chg;
    });
  }
  function isLeveragedBase(base) {
    return /(UP|DOWN|BULL|BEAR|\dL|\dS)$/i.test(String(base || ""));
  }
  function pitList(s) {
    const tape = (s && s.cube_tape) || {};
    const best = {};
    function consider(name) {
      const key = String(name || "").toUpperCase();
      if (!key || PIT_SKIP[key] || isLeveragedBase(key) || isJailed(s, key)) return;
      if (best[key]) return;
      const p = printOf(s, key);
      if (typeof p.chg !== "number") return;
      best[key] = { asset: key, chg: p.chg };
    }
    PIT_CORE.forEach(consider);
    Object.keys(tape).forEach(consider);
    const rows = [];
    const picked = {};
    PIT_CORE.forEach(function (name) {
      const row = best[name];
      if (!row) return;
      picked[name] = true;
      rows.push({
        asset: name,
        portion: 0.14,
        chg: row.chg,
      });
    });
    Object.keys(best).map(function (k) { return best[k]; })
      .filter(function (r) { return !picked[r.asset] && r.chg > 0; })
      .sort(function (a, b) { return b.chg - a.chg; })
      .slice(0, PIT_PUMPS)
      .forEach(function (r) {
        rows.push({
          asset: r.asset,
          portion: 0.05 + Math.min(0.16, r.chg * 1.5),
          chg: r.chg,
        });
      });
    return rows;
  }
  function syncPit(s) {
    syncBalls(bagPit, pitList(s));
  }
  function paintJail(j) {
    const nEl = $("jail-count");
    const note = $("jail-note");
    const n = j && typeof j.n === "number" ? j.n : ((j && j.inmates) || []).length;
    if (nEl) nEl.textContent = n ? String(n) : "EMPTY";
    if (note) note.textContent = (j && j.note) || "empty — five scans with no Kraken sell to lock";
  }
  function syncJail(j) {
    const list = ((j && j.inmates) || []).slice(0, 16).map(function (row) {
      return {
        asset: String(row.asset || "").toUpperCase(),
        portion: 0.16,
        tone: -1,
      };
    });
    syncBalls(paperPit, list);
  }
  function bounceWalls(b, W, H, pad) {
    const p = pad || 0;
    if (b.x - b.r < p) { b.x = b.r + p; b.vx = Math.abs(b.vx); }
    else if (b.x + b.r > W - p) { b.x = W - p - b.r; b.vx = -Math.abs(b.vx); }
    if (b.y - b.r < p) { b.y = b.r + p; b.vy = Math.abs(b.vy); }
    else if (b.y + b.r > H - p) { b.y = H - p - b.r; b.vy = -Math.abs(b.vy); }
  }
  function collidePair(a, b, W, H, pad, bounce, drag) {
    let dx = b.x - a.x;
    let dy = b.y - a.y;
    const dist = Math.hypot(dx, dy) || 0.0001;
    const min = a.r + b.r;
    if (dist >= min) return;
    const nx = dx / dist;
    const ny = dy / dist;
    const ma = a.r * a.r;
    const mb = b.r * b.r;
    const sum = ma + mb || 1;
    const overlap = (min - dist) + 0.2;
    if (a !== drag) { a.x -= nx * overlap * (mb / sum); a.y -= ny * overlap * (mb / sum); }
    if (b !== drag) { b.x += nx * overlap * (ma / sum); b.y += ny * overlap * (ma / sum); }
    bounceWalls(a, W, H, pad);
    bounceWalls(b, W, H, pad);
    if (!bounce) return;
    const vn = (b.vx - a.vx) * nx + (b.vy - a.vy) * ny;
    if (vn > 0) return;
    a.vx += vn * nx;
    a.vy += vn * ny;
    b.vx -= vn * nx;
    b.vy -= vn * ny;
  }
  function stepBilliard(p, dt) {
    const W = p.w;
    const H = p.h;
    const balls = p.balls;
    const drag = p.drag || null;
    for (let i = 0; i < balls.length; i++) {
      const b = balls[i];
      if (b === drag) continue;
      b.x += b.vx * dt;
      b.y += b.vy * dt;
      bounceWalls(b, W, H, p.pad);
    }
    for (let i = 0; i < balls.length; i++) {
      for (let j = i + 1; j < balls.length; j++) collidePair(balls[i], balls[j], W, H, p.pad, true, drag);
    }
    for (let i = 0; i < balls.length; i++) {
      const b = balls[i];
      if (b === drag) continue;
      const cur = Math.hypot(b.vx, b.vy) || 1;
      const spd = b.spd || PIT_SPD;
      b.vx *= spd / cur;
      b.vy *= spd / cur;
    }
  }
  function stepPit(p, dt) {
    if (p.w < 16 || p.h < 16 || !p.balls.length) return;
    stepBilliard(p, dt);
  }
  function rgbOf(chg) {
    const t = Math.min(1, Math.abs(chg || 0) / 0.12);
    if (chg > 0) return [Math.round(12 + 18 * t), Math.round(78 + 120 * t), Math.round(52 + 55 * t)];
    if (chg < 0) return [Math.round(96 + 130 * t), Math.round(24 + 18 * t), Math.round(40 + 28 * t)];
    return [58, 66, 82];
  }
  function pitPct(n) {
    if (typeof n !== "number" || !isFinite(n)) return "";
    return (n > 0 ? "+" : "") + (n * 100).toFixed(2) + "%";
  }
  function drawChip(p, b) {
    const ctx = p.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
    ctx.closePath();
    ctx.fillStyle = "#0a101c";
    ctx.fill();
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = b.tone > 0 ? "#3dd68c" : (b.tone < 0 ? "#ff5d6c" : "rgba(232,184,109,0.5)");
    ctx.stroke();
    ctx.clip();
    const img = b.img;
    if (img && img.complete && img.naturalWidth) {
      const sz = b.r * 1.62;
      ctx.drawImage(img, b.x - sz / 2, b.y - sz / 2, sz, sz);
    } else {
      ctx.fillStyle = "#e8b86d";
      ctx.font = "600 " + Math.max(8, Math.round(b.r * 0.4)) + "px IBM Plex Sans, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(b.asset).slice(0, 4), b.x, b.y);
    }
    ctx.restore();
  }
  function drawBubble(p, b) {
    const ctx = p.ctx;
    const chg = (typeof b.chg === "number") ? b.chg : b.tone;
    const rgb = rgbOf(chg);
    const fill = "rgb(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ")";
    const r = b.r * (p.hover === b || p.drag === b ? 1.06 : 1);
    ctx.save();
    ctx.shadowColor = "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",0.45)";
    ctx.shadowBlur = Math.max(8, r * 0.35);
    ctx.beginPath();
    ctx.arc(b.x, b.y, r, 0, Math.PI * 2);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
    ctx.shadowBlur = 0;
    const gloss = ctx.createRadialGradient(b.x - r * 0.32, b.y - r * 0.38, r * 0.05, b.x, b.y, r);
    gloss.addColorStop(0, "rgba(255,255,255,0.42)");
    gloss.addColorStop(0.35, "rgba(255,255,255,0.08)");
    gloss.addColorStop(1, "rgba(0,0,0,0.22)");
    ctx.fillStyle = gloss;
    ctx.fill();
    ctx.lineWidth = 1.2;
    ctx.strokeStyle = chg > 0 ? "rgba(180,255,210,0.45)" : (chg < 0 ? "rgba(255,190,190,0.4)" : "rgba(220,220,230,0.25)");
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(b.x, b.y, r, 0, Math.PI * 2);
    ctx.clip();
    const img = b.img;
    const showPct = r >= 24;
    const showName = r >= 18;
    const icon = showName ? r * 0.62 : r * 1.15;
    const iconY = showName ? b.y - r * (showPct ? 0.28 : 0.08) : b.y;
    if (img && img.complete && img.naturalWidth) {
      ctx.drawImage(img, b.x - icon / 2, iconY - icon / 2, icon, icon);
    }
    ctx.fillStyle = "#fff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    if (showName) {
      ctx.font = "700 " + Math.max(9, Math.round(r * 0.28)) + "px Space Grotesk, Inter, sans-serif";
      ctx.fillText(String(b.asset), b.x, showPct ? b.y + r * 0.18 : b.y + r * 0.38);
    }
    if (showPct) {
      ctx.font = "600 " + Math.max(9, Math.round(r * 0.24)) + "px IBM Plex Mono, monospace";
      ctx.fillText(pitPct(chg), b.x, b.y + r * 0.46);
    }
    ctx.restore();
  }
  function drawPit(p) {
    const ctx = p.ctx;
    if (!ctx) return;
    const viewW = p.vw || p.w;
    const viewH = p.vh || p.h;
    ctx.setTransform(p.dpr, 0, 0, p.dpr, 0, 0);
    ctx.clearRect(0, 0, viewW, viewH);
    ctx.save();
    ctx.translate(-(p.camX || 0), -(p.camY || 0));
    const top = p.hover || p.drag;
    for (let i = 0; i < p.balls.length; i++) {
      const b = p.balls[i];
      if (b === top) continue;
      if (p.foam) drawBubble(p, b);
      else drawChip(p, b);
    }
    if (top) {
      if (p.foam) drawBubble(p, top);
      else drawChip(p, top);
    }
    ctx.restore();
  }
  function sizePit(p) {
    const box = $(p.boxId);
    const c = p.canvas;
    if (!box || !c) return;
    const r = box.getBoundingClientRect();
    p.dpr = Math.min(2, window.devicePixelRatio || 1);
    p.vw = Math.max(1, Math.floor(r.width));
    p.vh = Math.max(1, Math.floor(r.height));
    p.w = Math.max(1, Math.floor(p.vw * (p.unseenX || 1)));
    p.h = Math.max(1, Math.floor(p.vh * (p.unseenY || 1)));
    p.camX = (p.w - p.vw) / 2;
    p.camY = (p.h - p.vh) / 2;
    c.width = Math.floor(p.vw * p.dpr);
    c.height = Math.floor(p.vh * p.dpr);
    for (let i = 0; i < p.balls.length; i++) {
      const b = p.balls[i];
      const pad = p.pad || 0;
      const tight = p.vh < 140 || p.vw < 280;
      const cap = Math.max(8, Math.min(tight ? 16 : 36, Math.min(p.vw, p.vh) * (tight ? 0.18 : 0.36)));
      if (b.r > cap) b.r = cap;
      b.x = Math.min(Math.max(b.r + pad, b.x), Math.max(b.r + pad, p.w - pad - b.r));
      b.y = Math.min(Math.max(b.r + pad, b.y), Math.max(b.r + pad, p.h - pad - b.r));
    }
  }
  function pitsFrame(t) {
    const dt = Math.min(0.033, ((t - (pitsLast || t)) / 1000) || 0.016);
    pitsLast = t;
    for (let i = 0; i < pits.length; i++) {
      stepPit(pits[i], dt);
      drawPit(pits[i]);
    }
    pitsRaf = requestAnimationFrame(pitsFrame);
  }
  function pitLocal(p, ev) {
    const box = p.canvas.getBoundingClientRect();
    const x = (ev.clientX - box.left) * ((p.vw || box.width) / (box.width || 1)) + (p.camX || 0);
    const y = (ev.clientY - box.top) * ((p.vh || box.height) / (box.height || 1)) + (p.camY || 0);
    return { x: x, y: y };
  }
  function hitBall(p, pt) {
    let best = null;
    let bestD = 1e9;
    for (let i = 0; i < p.balls.length; i++) {
      const b = p.balls[i];
      const d = Math.hypot(pt.x - b.x, pt.y - b.y);
      if (d <= b.r + 2 && d < bestD) { best = b; bestD = d; }
    }
    return best;
  }
  function bindFoamPointer(p) {
    const c = p.canvas;
    if (!c || c.dataset.foamBound) return;
    c.dataset.foamBound = "1";
    c.addEventListener("pointerdown", function (ev) {
      const hit = hitBall(p, pitLocal(p, ev));
      if (!hit) return;
      p.drag = hit;
      p.hover = hit;
      p.lastPtr = { x: ev.clientX, y: ev.clientY, t: performance.now() };
      hit.vx = 0;
      hit.vy = 0;
      try { c.setPointerCapture(ev.pointerId); } catch (err) {}
      ev.preventDefault();
    });
    c.addEventListener("pointermove", function (ev) {
      const pt = pitLocal(p, ev);
      if (p.drag) {
        const now = performance.now();
        const last = p.lastPtr || { x: ev.clientX, y: ev.clientY, t: now };
        const dt = Math.max(0.008, (now - last.t) / 1000);
        p.drag.vx = (ev.clientX - last.x) / dt * 0.45;
        p.drag.vy = (ev.clientY - last.y) / dt * 0.45;
        p.drag.x = pt.x;
        p.drag.y = pt.y;
        bounceWalls(p.drag, p.w, p.h, p.pad);
        p.lastPtr = { x: ev.clientX, y: ev.clientY, t: now };
      } else {
        p.hover = hitBall(p, pt);
      }
    });
    function endDrag() {
      if (p.drag) {
        const sp = Math.hypot(p.drag.vx, p.drag.vy);
        if (sp > 280) { p.drag.vx *= 280 / sp; p.drag.vy *= 280 / sp; }
      }
      p.drag = null;
    }
    c.addEventListener("pointerup", endDrag);
    c.addEventListener("pointercancel", endDrag);
    c.addEventListener("pointerleave", function () {
      if (!p.drag) p.hover = null;
    });
  }
  function startPit() {
    pits.forEach(function (p) {
      p.canvas = $(p.canvasId);
      if (!p.canvas) return;
      p.ctx = p.canvas.getContext("2d");
      sizePit(p);
      if (p.foam) bindFoamPointer(p);
      if (!p.ro && typeof ResizeObserver !== "undefined") {
        p.ro = new ResizeObserver(function () { sizePit(p); });
        const box = $(p.boxId);
        if (box) p.ro.observe(box);
      }
    });
    window.addEventListener("resize", function () {
      linePitBottoms();
      pits.forEach(sizePit);
    });
    if (!pitsRaf) pitsRaf = requestAnimationFrame(pitsFrame);
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        if (pitsRaf) cancelAnimationFrame(pitsRaf);
        pitsRaf = 0;
      } else if (!pitsRaf) {
        pitsLast = 0;
        pitsRaf = requestAnimationFrame(pitsFrame);
      }
    });
  }

  async function tick() {
    try {
      const r = await fetch("/api/state", { cache: "no-store" });
      if (!r.ok) return;
      render(await r.json());
    } catch (err) {
      return;
    }
  }
  const LIVE_PHRASE = "I UNDERSTAND THIS SPENDS REAL MONEY";
  function liveFieldGaps() {
    const gaps = [];
    const phrase = ($("live-phrase") && $("live-phrase").value || "").trim();
    if (phrase !== LIVE_PHRASE) gaps.push("confirm sentence");
    return gaps;
  }
  function clearLiveSecrets() {
    ["live-phrase"].forEach(function (id) {
      const el = $(id);
      if (el) el.value = "";
    });
  }
  function setLiveOpen(on) {
    const gate = $("live-gate");
    if (!gate) return;
    gate.hidden = !on;
    if (!on) {
      clearLiveSecrets();
      const msg = $("live-msg");
      if (msg) msg.textContent = "";
    }
  }
  function bindLiveGate() {
    const open = $("live-open");
    const check = $("live-check");
    const close = $("live-close");
    const gate = $("live-gate");
    if (!open || !check || !close || !gate) return;
    open.addEventListener("click", function (ev) {
      ev.preventDefault();
      setLiveOpen(true);
    });
    close.addEventListener("click", function (ev) {
      ev.preventDefault();
      setLiveOpen(false);
    });
    check.addEventListener("click", function (ev) {
      ev.preventDefault();
      const gaps = liveFieldGaps();
      const msg = $("live-msg");
      if (!msg) return;
      if (gaps.length) {
        msg.textContent = "Still paper. Missing: " + gaps.join(", ") + ".";
        return;
      }
      msg.textContent = "Information is complete. This paper book still cannot go live. Live is a second desk.";
    });
    gate.addEventListener("click", function (ev) {
      if (ev.target === gate) setLiveOpen(false);
    });
  }

  startPit();
  bindLiveGate();
  udBase = loadUd();
  if (udBase) paintUd();
  tick();
  setInterval(tick, 3000);
  setInterval(function () {
    paintHb();
    paintUd();
    paintPlayhead();
  }, 1000);
  setInterval(tickXMoney, 50);
})();
