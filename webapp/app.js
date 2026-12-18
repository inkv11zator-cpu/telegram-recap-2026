(() => {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
    try {
      tg.setHeaderColor("#1d4ed8");
      tg.setBackgroundColor("#2e1b69");
    } catch (_) {}
  }

  const params = new URLSearchParams(window.location.search);
  const urlToken = params.get("token") || "";
  const isDemo = params.get("demo") === "1";

  const state = {
    data: null,
    runtimeToken: urlToken,
    localDemo: isDemo,
    slideIndex: 0,
    slidesMeta: [],
    pollTimer: null,
    resendTimer: null,
    lastSetupPhase: "",
    selectedTz: 3,
    snippetsComment: null,
    lastSwipeTs: 0,
  };

  const SLIDE_MOODS = [
    "radial-gradient(circle at 20% 20%, rgba(56, 189, 248, 0.38), transparent 60%)",
    "radial-gradient(circle at 80% 25%, rgba(99, 102, 241, 0.45), transparent 65%)",
    "radial-gradient(circle at 50% 20%, rgba(236, 72, 153, 0.36), rgba(99, 102, 241, 0.25) 60%, transparent)",
    "radial-gradient(circle at 25% 70%, rgba(34, 211, 238, 0.36), transparent 62%)",
    "radial-gradient(circle at 80% 30%, rgba(129, 140, 248, 0.45), rgba(30, 27, 75, 0.3) 70%)",
    "radial-gradient(circle at 50% 25%, rgba(245, 158, 11, 0.30), rgba(124, 58, 237, 0.32) 65%)",
    "radial-gradient(circle at 75% 75%, rgba(16, 185, 129, 0.32), transparent 65%)",
    "radial-gradient(circle at 30% 20%, rgba(250, 204, 21, 0.28), rgba(168, 85, 247, 0.34) 65%)",
    "radial-gradient(circle at 50% 50%, rgba(56, 189, 248, 0.34), rgba(139, 92, 246, 0.35) 70%)",
  ];

  function haptic(type = "light") {
    try {
      tg?.HapticFeedback?.impactOccurred(type);
    } catch (_) {}
  }

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 2500);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function sanitizeSafeHtml(raw) {
    const div = document.createElement("div");
    div.innerHTML = String(raw || "").replace(/\n/g, "<br>");
    const allowed = new Set(["B", "STRONG", "I", "EM", "BR"]);
    const walk = (node) => {
      for (const child of Array.from(node.childNodes)) {
        if (child.nodeType === Node.ELEMENT_NODE) {
          if (!allowed.has(child.tagName)) {
            node.replaceChild(document.createTextNode(child.textContent || ""), child);
          } else {
            for (const attr of Array.from(child.attributes)) {
              child.removeAttribute(attr.name);
            }
            walk(child);
          }
        }
      }
    };
    walk(div);
    return div.innerHTML;
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("ru-RU");
  }

  function initials(name) {
    const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    return (parts[0] || "?").slice(0, 2).toUpperCase();
  }

  function svgIcon(name, size = 16) {
    const paths = {
      download:
        `<path d="M12 3v12"/><path d="M7 11l5 5 5-5"/><path d="M5 20h14"/>`,
      phone:
        `<rect x="6" y="2" width="12" height="20" rx="3"/><line x1="11" y1="18" x2="13" y2="18"/>`,
      qr:
        `<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM20 14v3M14 20h7"/>`,
      upload:
        `<path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M4 20h16"/>`,
      crown:
        `<path d="M3 18h18l-1.5-10-4.5 4-3-6-3 6-4.5-4z"/>`,
      bolt:
        `<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>`,
      mic:
        `<rect x="9" y="2" width="6" height="11" rx="3"/><path d="M5 10a7 7 0 0 0 14 0"/><line x1="12" y1="17" x2="12" y2="22"/>`,
      moon:
        `<path d="M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8z"/>`,
      sparkles:
        `<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>`,
      scale:
        `<line x1="12" y1="3" x2="12" y2="21"/><path d="M5 7h14"/><path d="M3 15h4l-2-6zM17 15h4l-2-6z"/>`,
      pen:
        `<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>`,
      lock:
        `<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>`,
      eye:
        `<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z"/><circle cx="12" cy="12" r="2.5"/>`,
      send:
        `<path d="M22 2L11 13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>`,
      shield:
        `<path d="M12 3l7 3v5c0 5-3.2 8.7-7 10-3.8-1.3-7-5-7-10V6l7-3z"/>`,
      clock:
        `<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/>`,
      share:
        `<path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/>`,
    };
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${paths[name] || paths.sparkles}</svg>`;
  }

  // Современные глянцевые векторные персонажи-маскоты (без юникод-эмодзи)
  function mascotSvg(variant) {
    const uid = Math.random().toString(36).slice(2, 7);
    const body = `
      <defs>
        <radialGradient id="g-${uid}" cx="38%" cy="30%" r="70%">
          <stop offset="0%" stop-color="#fde047"/>
          <stop offset="65%" stop-color="#facc15"/>
          <stop offset="100%" stop-color="#eab308"/>
        </radialGradient>
      </defs>
      <path d="M28 84 C26 52, 34 26, 60 26 C86 26, 94 52, 92 84 Z" fill="url(#g-${uid})"/>
      <ellipse cx="47" cy="40" rx="10" ry="6" fill="#fef9c3" opacity="0.55" transform="rotate(-18 47 40)"/>
    `;
    const beak = `<ellipse cx="60" cy="60" rx="11" ry="6.5" fill="#f97316"/><path d="M51 60 Q60 65 69 60" stroke="#c2410c" stroke-width="1.8" fill="none" stroke-linecap="round"/>`;
    let extras = "";
    let eyes = `<circle cx="46" cy="50" r="4.2" fill="#0f172a"/><circle cx="74" cy="50" r="4.2" fill="#0f172a"/><circle cx="47.3" cy="48.5" r="1.3" fill="#fff"/><circle cx="75.3" cy="48.5" r="1.3" fill="#fff"/>`;

    if (variant === "celebrate") {
      eyes = `<path d="M40 50 Q46 43 52 50" stroke="#0f172a" stroke-width="3" fill="none" stroke-linecap="round"/><path d="M68 50 Q74 43 80 50" stroke="#0f172a" stroke-width="3" fill="none" stroke-linecap="round"/>`;
      extras = `
        <path d="M20 28 L23 35 L30 38 L23 41 L20 48 L17 41 L10 38 L17 35 Z" fill="#38bdf8"/>
        <path d="M98 22 L100 28 L106 30 L100 32 L98 38 L96 32 L90 30 L96 28 Z" fill="#f472b6"/>
        <path d="M60 8 L62 15 L69 17 L62 19 L60 26 L58 19 L51 17 L58 15 Z" fill="#fef08a"/>
      `;
    } else if (variant === "heart") {
      extras = `<path d="M88 30 C88 24, 96 22, 99 28 C102 22, 110 24, 110 30 C110 38, 99 44, 99 44 C99 44, 88 38, 88 30 Z" fill="#fb7185"/>`;
    } else if (variant === "cool") {
      eyes = `
        <rect x="35" y="43" width="21" height="12" rx="4" fill="#0f172a"/>
        <rect x="64" y="43" width="21" height="12" rx="4" fill="#0f172a"/>
        <line x1="56" y1="48" x2="64" y2="48" stroke="#0f172a" stroke-width="3"/>
        <line x1="39" y1="46" x2="45" y2="52" stroke="#38bdf8" stroke-width="1.8" stroke-linecap="round"/>
        <line x1="68" y1="46" x2="74" y2="52" stroke="#38bdf8" stroke-width="1.8" stroke-linecap="round"/>
      `;
    } else if (variant === "night") {
      extras = `<path d="M94 20 A11 11 0 1 0 108 34 A8.5 8.5 0 1 1 94 20 Z" fill="#bae6fd"/><circle cx="24" cy="28" r="3" fill="#fef08a"/>`;
    } else if (variant === "music") {
      extras = `
        <path d="M30 52 C30 20, 90 20, 90 52" stroke="#e2e8f0" stroke-width="5.5" fill="none" stroke-linecap="round"/>
        <rect x="23" y="46" width="11" height="20" rx="5" fill="#38bdf8"/>
        <rect x="86" y="46" width="11" height="20" rx="5" fill="#38bdf8"/>
      `;
    } else if (variant === "trophy") {
      extras = `<path d="M40 28 L46 14 L60 22 L74 14 L80 28 Z" fill="#fb923c" stroke="#fef08a" stroke-width="2" stroke-linejoin="round"/>`;
    }

    return `<svg class="mascot-peeking" viewBox="0 0 120 96" aria-hidden="true">${extras}${body}${eyes}${beak}</svg>`;
  }

  function apiHeaders(extra = {}) {
    const headers = { ...extra };
    if (state.localDemo && !state.runtimeToken) return headers;
    if (state.runtimeToken) headers["X-Recap-Token"] = state.runtimeToken;
    if (tg?.initData) headers["X-Telegram-Init-Data"] = tg.initData;
    return headers;
  }

  function apiUrl(relPath) {
    const sep = relPath.includes("?") ? "&" : "?";
    if (state.localDemo && !state.runtimeToken && (!tg?.initData || state.localDemo)) {
      if (state.localDemo && !state.runtimeToken) return `${relPath}${sep}demo=1`;
    }
    if (state.runtimeToken) return `${relPath}${sep}token=${encodeURIComponent(state.runtimeToken)}`;
    return relPath;
  }

  async function apiFetch(relPath, options = {}) {
    const headers = options.skipAuth ? (options.headers || {}) : apiHeaders(options.headers || {});
    const res = await fetch(apiUrl(relPath), { ...options, headers });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.error || `Ошибка ${res.status}`);
    return json;
  }

  function triggerDownload(url, filename) {
    const absUrl = new URL(url, window.location.href).toString();
    haptic("medium");
    if (tg && typeof tg.downloadFile === "function") {
      try {
        tg.downloadFile({ url: absUrl, file_name: filename }, (accepted) => {
          if (accepted) showToast("Карточка сохраняется");
        });
        return;
      } catch (_) {}
    }
    const a = document.createElement("a");
    a.href = absUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    showToast("Скачивание началось");
  }

  async function sendCardToChat(kind, btn) {
    haptic("medium");
    if (btn) btn.disabled = true;
    try {
      await apiFetch("api/send-card", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind }),
      });
      showToast("Отправлено в чат с ботом");
    } catch (err) {
      showToast(err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function animateCounter(el, target) {
    const start = performance.now();
    const dur = 1100;
    function step(now) {
      const t = Math.min(1, (now - start) / dur);
      const ease = 1 - Math.pow(1 - t, 4);
      el.textContent = fmtNum(Math.round(target * ease));
      if (t < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  function downloadButtonHtml(kind, cards, label = "Скачать карточку") {
    const card = cards.find((c) => c.kind === kind) || cards[0];
    if (!card) return "";
    return `
      <div class="slide-bottom-cta stagger d3">
        <button class="pill-action-btn" data-dl-kind="${escapeHtml(card.kind)}">
          ${svgIcon("download", 17)}
          <span>${escapeHtml(label)}</span>
        </button>
      </div>`;
  }

  function buildWrappedSlides(payload) {
    const s = payload.stats;
    const cards = payload.cards || [];
    const poy = s.person_of_year;
    const fg = s.forgotten_chat;

    const maxMonth = Math.max(1, ...(s.monthly_counts || [1]));
    const peakMonthIdx = (s.monthly_counts || []).indexOf(maxMonth);
    const shortMonths = ["Я", "Ф", "М", "А", "М", "И", "И", "А", "С", "О", "Н", "Д"];
    const fullMonths = [
      "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
      "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
    ];
    const hourly = Array.isArray(s.hourly_distribution) && s.hourly_distribution.length === 24
      ? s.hourly_distribution
      : new Array(24).fill(1);
    const maxHour = Math.max(1, ...hourly);
    const outPct = s.total_messages > 0 ? Math.round((s.outgoing_messages / s.total_messages) * 100) : 50;
    const topMax = Math.max(1, ...((s.top_contacts || []).map((c) => c.total_messages)));
    const highlights = s.highlights || [];

    const ringRadius = 40;
    const ringCirc = Math.round(2 * Math.PI * ringRadius * 10) / 10;
    const poyShareClamped = poy ? Math.max(4, Math.min(100, poy.share_percent || 12)) : 0;
    const poyDashOffset = Math.round((ringCirc * (1 - poyShareClamped / 100)) * 10) / 10;
    const poyOutPct = poy && poy.total_messages > 0
      ? Math.round((poy.outgoing_messages / poy.total_messages) * 100)
      : 50;

    const slides = [
      // 1. Приветствие (тизер-вход без преждевременного дампа общих итогов)
      {
        title: "Твой год",
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            <div class="spark-layer" aria-hidden="true">
              <span class="spark-dot s1"></span><span class="spark-dot s2"></span>
              <span class="spark-dot s3"></span><span class="spark-dot s4"></span>
            </div>
            ${mascotSvg("celebrate")}
            <div class="card-pill">Telegram Wrapped ${s.year}</div>
            <h1 class="card-title">Твой ${s.year} год</h1>
            <p class="card-sub">Собрали все личные переписки за год в одну живую историю.</p>
            <div class="swipe-hint">Свайпай влево или жми дальше</div>
          </div>
          <div class="slide-bottom-cta stagger d3">
            <button class="pill-action-btn" id="intro-next-btn">Открыть итоги</button>
          </div>`,
      },

      // 2. Всего сообщений + живой баланс входящих/исходящих
      {
        title: "Масштаб года",
        counter: true,
        meters: true,
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            ${mascotSvg("cool")}
            <div class="card-pill">Весь ${s.year} год</div>
            <div class="hero-number" id="wrapped-total-num">0</div>
            <p class="card-sub">
              сообщений в ${s.dialogs_with_messages || s.dialogs_scanned} личных диалогах
            </p>
            <div class="dual-meter-wrap stagger d1">
              <div class="dual-meter-labels">
                <span>От тебя · ${fmtNum(s.outgoing_messages)} (${outPct}%)</span>
                <span>Тебе · ${100 - outPct}%</span>
              </div>
              <div class="dual-meter-bar">
                <div class="dual-meter-fill" data-fill-w="${outPct}"></div>
              </div>
            </div>
            <div class="grid-tiles stagger d2">
              <div class="glass-tile">
                <div class="glass-tile-lbl">Серия без пауз</div>
                <div class="glass-tile-val">${s.longest_streak_days} дн.</div>
              </div>
              <div class="glass-tile">
                <div class="glass-tile-lbl">Средний текст</div>
                <div class="glass-tile-val">${Math.round(s.avg_message_length || 0)} симв.</div>
              </div>
            </div>
          </div>
          ${downloadButtonHtml("overview", cards)}`,
      },

      // 3. Человек года с кольцом доли общения и шкалой взаимности
      {
        title: "Человек года",
        ring: poy ? poyDashOffset : null,
        meters: true,
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            ${mascotSvg("heart")}
            <div class="card-pill">Человек года</div>
            ${
              poy
                ? `<div class="avatar-ring-wrap">
                     <svg class="avatar-ring-svg" viewBox="0 0 88 88">
                       <circle class="ring-track" cx="44" cy="44" r="${ringRadius}"/>
                       <circle class="ring-progress" id="poy-ring-circle" cx="44" cy="44" r="${ringRadius}"
                         stroke-dasharray="${ringCirc}" stroke-dashoffset="${ringCirc}"/>
                     </svg>
                     <div class="avatar-bubble">${escapeHtml(initials(poy.name))}</div>
                   </div>
                   <h2 class="card-title" style="font-size:27px;">${escapeHtml(poy.name)}</h2>
                   <p class="card-sub">
                     ${fmtNum(poy.total_messages)} сообщений — ${poy.share_percent}% твоего года
                   </p>
                   <div class="dual-meter-wrap stagger d1">
                     <div class="dual-meter-labels">
                       <span>Ты: ${fmtNum(poy.outgoing_messages)}</span>
                       <span>Ответ: ${escapeHtml(poy.reply_label)}</span>
                     </div>
                     <div class="dual-meter-bar">
                       <div class="dual-meter-fill" data-fill-w="${poyOutPct}"></div>
                     </div>
                   </div>`
                : `<h2 class="card-title">Пока секрет</h2>
                   <p class="card-sub">В этом году было слишком мало личных переписок.</p>`
            }
          </div>
          ${downloadButtonHtml("person", cards)}`,
      },

      // 4. Ближний круг — Топ-5 с живыми шкалами
      {
        title: "Пятёрка года",
        meters: true,
        html: `
          <div class="frosted-card sheen stagger">
            <div class="card-pill">Ближний круг ${s.year}</div>
            <h2 class="card-title" style="font-size:24px;">С кем общались чаще</h2>
            <div class="inner-list">
              ${(s.top_contacts || [])
                .map((c, idx) => {
                  const barW = Math.max(12, Math.round((c.total_messages / topMax) * 100));
                  return `
                  <div class="inner-row">
                    <div class="row-fill-bar" data-fill-w="${barW}"></div>
                    <div class="inner-row-left">
                      <span class="row-icon">${idx + 1}</span>
                      <div style="min-width:0;">
                        <div class="row-title">${escapeHtml(c.name)}</div>
                        <div class="row-sub">${c.share_percent}% года · баланс ${Math.round(c.symmetry_pct)}%</div>
                      </div>
                    </div>
                    <div class="row-val">${fmtNum(c.total_messages)}</div>
                  </div>`;
                })
                .join("")}
            </div>
          </div>
          ${downloadButtonHtml("summary", cards)}`,
      },

      // 5. Твой ритм: 24-часовая волна + самый горячий день
      {
        title: "Твой ритм",
        hoursWave: true,
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            ${mascotSvg("night")}
            <div class="card-pill" id="hour-tap-pill">Пиковый час · ${escapeHtml(s.peak_hour_label)}</div>
            <h2 class="card-title" style="font-size:32px;">${escapeHtml(s.busiest_day_label)}</h2>
            <p class="card-sub">Самый жаркий день года — ${fmtNum(s.busiest_day_count)} сообщений.</p>
            <div class="hours-wave" id="wrapped-hours-wave">
              ${hourly
                .map((cnt, hIdx) => {
                  const hPct = cnt > 0 ? Math.max(14, Math.round((cnt / maxHour) * 100)) : 8;
                  return `<div class="h-col ${hIdx === s.peak_hour ? "peak" : ""}" data-hidx="${hIdx}" data-hpct="${hPct}">
                    <div class="h-bar"></div>
                  </div>`;
                })
                .join("")}
            </div>
            <div class="hours-axis"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>23:00</span></div>
            <div class="grid-tiles stagger d1">
              <div class="glass-tile">
                <div class="glass-tile-lbl">Скорость ответа</div>
                <div class="glass-tile-val" style="font-size:18px;">${escapeHtml(s.median_reply_label)}</div>
              </div>
              <div class="glass-tile">
                <div class="glass-tile-lbl">Ночные чаты</div>
                <div class="glass-tile-val">${s.night_owl_ratio}%</div>
              </div>
            </div>
          </div>
          ${downloadButtonHtml("moments", cards)}`,
      },

      // 6. Забытый диалог (если найден)
      ...(fg
        ? [
            {
              title: "Забытый чат",
              html: `
                <div class="frosted-card has-mascot sheen stagger">
                  ${mascotSvg("celebrate")}
                  <div class="card-pill">${svgIcon("clock", 13)}<span>Пауза года</span></div>
                  <h2 class="card-title" style="font-size:27px;">${escapeHtml(fg.name)}</h2>
                  <p class="card-sub">
                    ${fmtNum(fg.total_messages)} сообщений в первом полугодии, последнее — ${escapeHtml(fg.last_date_label)}.
                  </p>
                  <div class="dual-meter-wrap stagger d1">
                    <div class="row-title" style="white-space:normal;">Тишина длится ${fg.days_silent} дн.</div>
                    <div class="row-sub" style="margin-top:4px;">Отличный повод напомнить о себе</div>
                  </div>
                </div>
                ${downloadButtonHtml("moments", cards)}`,
            },
          ]
        : []),

      // 7. Медиа и живой пульс 12 месяцев
      {
        title: "Голос и месяцы",
        chart: true,
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            ${mascotSvg("music")}
            <div class="card-pill" id="month-tap-pill">Пик года — ${escapeHtml(s.peak_month_name)}</div>
            <div class="voice-wave-box">
              <div style="text-align:left;">
                <div class="glass-tile-lbl">Живые аудио и кружки</div>
                <div class="row-title" style="font-size:16px;margin-top:2px;">~${escapeHtml(s.media.audio_duration_label)}</div>
              </div>
              <div class="eq-bars" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span><span></span></div>
            </div>
            <div class="grid-tiles">
              <div class="glass-tile">
                <div class="glass-tile-lbl">Голосовые</div>
                <div class="glass-tile-val">${fmtNum(s.media.voice)}</div>
              </div>
              <div class="glass-tile">
                <div class="glass-tile-lbl">Кружки</div>
                <div class="glass-tile-val">${fmtNum(s.media.video_note)}</div>
              </div>
              <div class="glass-tile">
                <div class="glass-tile-lbl">Фотографии</div>
                <div class="glass-tile-val">${fmtNum(s.media.photo)}</div>
              </div>
              <div class="glass-tile">
                <div class="glass-tile-lbl">Стикеры</div>
                <div class="glass-tile-val">${fmtNum(s.media.sticker)}</div>
              </div>
            </div>
            <div class="months-chart" id="wrapped-months-chart">
              ${(s.monthly_counts || [])
                .map((val, idx) => {
                  const hPct = val > 0 ? Math.max(12, Math.round((val / maxMonth) * 100)) : 5;
                  return `<div class="m-col ${idx === peakMonthIdx ? "peak" : ""}" data-m="${idx}" data-h="${hPct}">
                    <div class="m-bar"></div>
                    <div class="m-lbl">${shortMonths[idx]}</div>
                  </div>`;
                })
                .join("")}
            </div>
          </div>
          ${downloadButtonHtml("media", cards)}`,
      },

      // 8. Твой характер и номинации
      {
        title: "Особые роли",
        html: `
          <div class="frosted-card has-mascot sheen stagger">
            ${mascotSvg("trophy")}
            <div class="card-pill">Твои люди и роли</div>
            <h2 class="card-title" style="font-size:25px;">${escapeHtml(s.archetype_title)}</h2>
            <p class="card-sub" style="margin-top:6px;">${sanitizeSafeHtml(payload.intro_fact)}</p>
            <div class="inner-list">
              ${(s.awards || [])
                .slice(0, 4)
                .map(
                  (a) => `
                  <div class="inner-row">
                    <div class="inner-row-left">
                      <span class="row-icon">${svgIcon(a.icon || "sparkles", 15)}</span>
                      <div style="min-width:0;">
                        <div class="row-title">${escapeHtml(a.title)}: ${escapeHtml(a.winner)}</div>
                        <div class="row-sub">${escapeHtml(a.meta)}</div>
                      </div>
                    </div>
                  </div>`
                )
                .join("")}
            </div>
          </div>
          ${downloadButtonHtml("awards", cards)}`,
      },

      // 9. Яркие моменты (если отобраны)
      ...(highlights.length
        ? [
            {
              title: "Моменты года",
              autoloadSnippets: true,
              html: `
                <div class="frosted-card sheen stagger">
                  <div class="card-pill">Яркие моменты</div>
                  <p class="card-sub" id="snippets-note" style="margin-top:0;margin-bottom:10px;">
                    Отрывки переписок, которые передают настроение этого года.
                  </p>
                  ${highlights
                    .slice(0, 4)
                    .map(
                      (h) => `
                      <div class="quote-item">
                        <div class="quote-head">
                          <span>${escapeHtml(h.speaker_alias)}</span>
                          <span>${escapeHtml(h.date_label)}</span>
                        </div>
                        <div>«${escapeHtml(h.text)}»</div>
                      </div>`
                    )
                    .join("")}
                </div>
                <div class="slide-bottom-cta stagger d3">
                  <button class="pill-action-btn" data-jump-final="1">К общим итогам ${s.year}</button>
                </div>`,
            },
          ]
        : []),

      // 10. Финал: сначала «Общие итоги 2026 года», затем коллекция карточек для скачивания
      {
        title: `Общие итоги ${s.year}`,
        scrollStart: true,
        counter: true,
        html: `
          <div class="frosted-card has-mascot sheen stagger" style="margin-top:44px;">
            <div class="spark-layer" aria-hidden="true">
              <span class="spark-dot s1"></span><span class="spark-dot s2"></span>
              <span class="spark-dot s3"></span><span class="spark-dot s4"></span>
            </div>
            ${mascotSvg("celebrate")}
            <div class="card-pill">Общие итоги ${s.year}</div>
            <div class="hero-number" data-count-to="${s.total_messages}">0</div>
            <p class="card-sub" style="margin-top:2px;">
              сообщений за весь год · ${s.dialogs_with_messages || s.dialogs_scanned} личных диалогов
            </p>
            <div class="grand-summary-grid stagger d1">
              <div class="grand-chip">
                <div class="grand-chip-lbl">Человек года</div>
                <div class="grand-chip-val">${poy ? escapeHtml(poy.name) : "—"}</div>
              </div>
              <div class="grand-chip">
                <div class="grand-chip-lbl">Пиковый час</div>
                <div class="grand-chip-val">${escapeHtml(s.peak_hour_label)}</div>
              </div>
              <div class="grand-chip">
                <div class="grand-chip-lbl">Жаркий день</div>
                <div class="grand-chip-val">${escapeHtml(s.busiest_day_label)}</div>
              </div>
              <div class="grand-chip">
                <div class="grand-chip-lbl">Голос и кружки</div>
                <div class="grand-chip-val">${fmtNum(s.media.voice + s.media.video_note)}</div>
              </div>
              <div class="grand-chip">
                <div class="grand-chip-lbl">Макс. серия</div>
                <div class="grand-chip-val">${s.longest_streak_days} дн. подряд</div>
              </div>
              <div class="grand-chip">
                <div class="grand-chip-lbl">Стиль года</div>
                <div class="grand-chip-val">${escapeHtml(s.archetype_title)}</div>
              </div>
            </div>
          </div>

          <div class="slide-bottom-cta stagger d2" style="margin-top:14px;">
            <button class="pill-action-btn" data-dl-kind="summary">
              ${svgIcon("download", 17)}
              <span>Скачать общие итоги</span>
            </button>
          </div>

          <div class="section-divider stagger d3" id="download-cards-section">
            <div class="card-pill" style="margin-bottom:4px;">Все постеры для Stories</div>
            <h3 class="section-divider-title">Скачать карточки</h3>
          </div>

          <div class="cards-grid stagger d4">
            ${cards
              .map(
                (c) => `
                <div class="card-tile">
                  <img class="card-thumb" src="${escapeHtml(c.preview_url)}" data-preview-kind="${escapeHtml(c.kind)}" alt="${escapeHtml(c.title)}" loading="lazy" />
                  <div class="card-tile-title">${escapeHtml(c.title)}</div>
                  <div class="card-tile-actions">
                    <button class="card-tile-dl" data-dl-kind="${escapeHtml(c.kind)}">
                      ${svgIcon("download", 14)}
                      <span>Скачать</span>
                    </button>
                    ${
                      payload.can_send_to_chat
                        ? `<button class="card-tile-chat" data-chat-kind="${escapeHtml(c.kind)}" title="Отправить файлом в чат">${svgIcon("send", 14)}</button>`
                        : ""
                    }
                  </div>
                </div>`
              )
              .join("")}
          </div>
          ${
            state.localDemo && !urlToken
              ? `<div class="final-links stagger d5">
                   <button id="demo-exit-btn" class="pill-action-btn">Создать свои итоги</button>
                 </div>`
              : `<div class="final-links stagger d5">
                   <button id="final-share-btn" class="pill-action-btn ghost">${svgIcon("share", 15)}<span>Текст</span></button>
                   ${payload.can_send_to_chat ? `<button id="final-restart-btn" class="pill-action-btn ghost">Заново</button><button id="final-wipe-btn" class="pill-action-btn ghost">Очистить</button>` : ""}
                 </div>`
          }`,
      },
    ];

    state.slidesMeta = slides;
    document.getElementById("wrapped-user-sub").textContent = `${s.owner_name} · ${s.year}`;

    const slidesEl = document.getElementById("step-slides");
    const barsEl = document.getElementById("step-bars");
    barsEl.style.setProperty("--bar-count", String(slides.length));

    slidesEl.innerHTML = slides
      .map(
        (sl, idx) =>
          `<div class="story-slide ${sl.scrollStart ? "scroll-start" : ""}" data-idx="${idx}">${sl.html}</div>`
      )
      .join("");

    barsEl.innerHTML = slides
      .map((_, i) => `<div class="story-bar" data-bar="${i}"><div class="story-bar-fill"></div></div>`)
      .join("");

    barsEl.querySelectorAll(".story-bar").forEach((bar) => {
      bar.addEventListener("click", (e) => {
        e.stopPropagation();
        haptic("light");
        goToSlide(Number(bar.dataset.bar));
      });
    });

    // Клики по часам дня
    slidesEl.querySelectorAll("#wrapped-hours-wave .h-col").forEach((col) => {
      col.addEventListener("click", (e) => {
        e.stopPropagation();
        const hIdx = Number(col.dataset.hidx);
        const hVal = hourly[hIdx] || 0;
        slidesEl.querySelectorAll("#wrapped-hours-wave .h-col").forEach((c) => c.classList.remove("selected"));
        col.classList.add("selected");
        const pill = document.getElementById("hour-tap-pill");
        if (pill) pill.textContent = `${String(hIdx).padStart(2, "0")}:00–${String(hIdx).padStart(2, "0")}:59 · ${fmtNum(hVal)}`;
        haptic("light");
      });
    });

    // Клики по месяцам
    slidesEl.querySelectorAll("#wrapped-months-chart .m-col").forEach((col) => {
      col.addEventListener("click", (e) => {
        e.stopPropagation();
        const mIdx = Number(col.dataset.m);
        const val = s.monthly_counts[mIdx] || 0;
        slidesEl.querySelectorAll("#wrapped-months-chart .m-col").forEach((c) => c.classList.remove("selected"));
        col.classList.add("selected");
        document.getElementById("month-tap-pill").textContent = `${fullMonths[mIdx]} — ${fmtNum(val)} сообщ.`;
        haptic("light");
      });
    });

    document.getElementById("intro-next-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      haptic("medium");
      goToSlide(1);
    });
    slidesEl.querySelectorAll("[data-jump-final]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        haptic("medium");
        goToSlide(slides.length - 1);
      });
    });

    // Индивидуальное скачивание на каждом слайде и карточке
    slidesEl.querySelectorAll("[data-dl-kind]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const card = cards.find((c) => c.kind === btn.dataset.dlKind);
        if (card) triggerDownload(card.download_url, card.filename);
      });
    });

    slidesEl.querySelectorAll("[data-chat-kind]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        sendCardToChat(btn.dataset.chatKind, btn);
      });
    });

    slidesEl.querySelectorAll("[data-preview-kind]").forEach((img) => {
      img.addEventListener("click", (e) => {
        e.stopPropagation();
        openLightbox(img.dataset.previewKind);
      });
    });

    document.getElementById("final-share-btn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      const txt = payload.share_text || "";
      try {
        if (navigator.share) await navigator.share({ text: txt });
        else if (navigator.clipboard) {
          await navigator.clipboard.writeText(txt);
          showToast("Текст итогов скопирован");
        }
      } catch (_) {}
    });

    document.getElementById("demo-exit-btn")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      state.localDemo = false;
      state.data = null;
      document.getElementById("app-shell").classList.add("hidden");
      handleStatePayload(await apiFetch("api/state"));
    });

    document.getElementById("final-restart-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      restartFlow();
    });
    document.getElementById("final-wipe-btn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      wipeRecap();
    });

    // Сенсорный свайп пальцем с live-откликом + тап влево/вправо как в Stories
    setupTouchDeck(slidesEl, slides.length);
    slidesEl.querySelectorAll(".story-slide").forEach((sl) => {
      sl.addEventListener("click", (e) => {
        if (Date.now() - state.lastSwipeTs < 350) return;
        if (e.target.closest("button, a, img, .m-col, .h-col")) return;
        const rect = sl.getBoundingClientRect();
        const relX = (e.clientX - rect.left) / rect.width;
        haptic("light");
        if (relX < 0.32) goToSlide(state.slideIndex - 1);
        else goToSlide(state.slideIndex + 1);
      });
    });

    renderChaptersSheet(slides);
    goToSlide(0);
  }

  function setupTouchDeck(slidesEl, totalCount) {
    let startX = 0;
    let startY = 0;
    let startTime = 0;
    let axis = ""; // "" | "h" | "v"
    let dx = 0;
    let neighborEl = null;

    slidesEl.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1) return;
      const t = e.touches[0];
      startX = t.clientX;
      startY = t.clientY;
      startTime = Date.now();
      axis = "";
      dx = 0;
      neighborEl = null;
    }, { passive: true });

    slidesEl.addEventListener("touchmove", (e) => {
      if (e.touches.length !== 1 || axis === "v") return;
      const t = e.touches[0];
      const curDx = t.clientX - startX;
      const curDy = t.clientY - startY;

      if (!axis) {
        if (Math.abs(curDx) < 10 && Math.abs(curDy) < 10) return;
        if (Math.abs(curDy) >= Math.abs(curDx) * 0.9) {
          axis = "v";
          return;
        }
        axis = "h";
      }

      dx = curDx;
      const slides = slidesEl.querySelectorAll(".story-slide");
      const cur = slides[state.slideIndex];
      if (!cur) return;

      // Сопротивление на краях
      if ((state.slideIndex === 0 && dx > 0) || (state.slideIndex === totalCount - 1 && dx < 0)) {
        dx *= 0.28;
      }

      const w = slidesEl.clientWidth || 360;
      const scale = Math.max(0.92, 1 - Math.abs(dx) / (w * 4.5));
      const tilt = Math.max(-12, Math.min(12, (dx / w) * 14));
      cur.classList.add("is-dragging");
      cur.style.transform = `translate3d(${dx}px, 0, 0) rotateY(${tilt}deg) scale(${scale})`;
      cur.style.opacity = String(Math.max(0.32, 1 - Math.abs(dx) / (w * 1.1)));

      const nextIdx = dx < 0 ? state.slideIndex + 1 : state.slideIndex - 1;
      const nextCand = nextIdx >= 0 && nextIdx < totalCount ? slides[nextIdx] : null;
      if (neighborEl && neighborEl !== nextCand) {
        neighborEl.classList.remove("is-dragging");
        neighborEl.style.transform = "";
        neighborEl.style.opacity = "";
      }
      neighborEl = nextCand;
      if (neighborEl) {
        const offsetBase = dx < 0 ? w * 0.92 : -w * 0.92;
        const progress = Math.min(1, Math.abs(dx) / w);
        const nTilt = Math.max(-10, Math.min(10, ((offsetBase + dx) / w) * 11));
        neighborEl.classList.add("is-dragging");
        neighborEl.style.transform = `translate3d(${offsetBase + dx}px, 0, 0) rotateY(${nTilt}deg) scale(${0.92 + 0.08 * progress})`;
        neighborEl.style.opacity = String(Math.min(1, 0.25 + progress * 0.75));
      }
    }, { passive: true });

    slidesEl.addEventListener("touchend", () => {
      if (axis !== "h") return;
      state.lastSwipeTs = Date.now();
      const dt = Date.now() - startTime;
      const w = slidesEl.clientWidth || 360;
      const shouldSwitch = Math.abs(dx) > w * 0.16 || (Math.abs(dx) > 24 && dt < 240);

      const slides = slidesEl.querySelectorAll(".story-slide");
      slides.forEach((el) => {
        el.classList.remove("is-dragging");
        el.style.transform = "";
        el.style.opacity = "";
      });

      if (shouldSwitch) {
        const target = dx < 0 ? state.slideIndex + 1 : state.slideIndex - 1;
        if (target >= 0 && target < totalCount) {
          haptic("light");
          goToSlide(target);
        }
      }
      axis = "";
      dx = 0;
      neighborEl = null;
    }, { passive: true });
  }

  function renderChaptersSheet(slides) {
    const list = document.getElementById("chapters-list");
    list.innerHTML = slides
      .map(
        (sl, idx) => `
        <button class="sheet-item ${idx === state.slideIndex ? "active" : ""}" data-jump="${idx}">
          <span>${idx + 1}. ${escapeHtml(sl.title)}</span>
          <span style="opacity:0.6;font-size:12px;">${idx + 1}/${slides.length}</span>
        </button>`
      )
      .join("");
    list.querySelectorAll("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.getElementById("chapters-modal").classList.add("hidden");
        goToSlide(Number(btn.dataset.jump));
      });
    });
  }

  async function loadSnippetsObservation() {
    if (state.snippetsComment !== null) return;
    const noteEl = document.getElementById("snippets-note");
    if (!noteEl) return;
    try {
      const res = await apiFetch("api/ai", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "snippets" }),
      });
      state.snippetsComment = sanitizeSafeHtml(res.html);
      const curNote = document.getElementById("snippets-note");
      if (curNote && state.snippetsComment) {
        curNote.innerHTML = state.snippetsComment;
      }
    } catch (_) {}
  }

  function goToSlide(idx) {
    const slides = Array.from(document.querySelectorAll(".story-slide"));
    const bars = Array.from(document.querySelectorAll(".story-bar"));
    if (!slides.length) return;

    const target = Math.max(0, Math.min(slides.length - 1, idx));
    slides.forEach((sl, i) => {
      sl.classList.remove("active", "prev-exit");
      if (i === target) sl.classList.add("active");
      else if (i < target) sl.classList.add("prev-exit");
    });

    bars.forEach((b, i) => {
      b.classList.toggle("done", i < target);
      b.classList.toggle("active", i === target);
    });

    // Динамическая смена настроения фона и лёгкий 3D-параллакс
    const moodEl = document.getElementById("bg-mood");
    const parallaxEl = document.getElementById("bg-parallax");
    if (moodEl) moodEl.style.background = SLIDE_MOODS[target % SLIDE_MOODS.length];
    if (parallaxEl) {
      const shiftX = ((target % 5) - 2) * -8;
      const shiftY = (target % 3) * -6;
      parallaxEl.style.transform = `translate3d(${shiftX}px, ${shiftY}px, 0)`;
    }

    state.slideIndex = target;
    document.querySelectorAll("#chapters-list .sheet-item").forEach((el, i) => {
      el.classList.toggle("active", i === target);
    });

    const cur = slides[target];
    cur.scrollTop = 0;

    const meta = state.slidesMeta[target];
    if (meta?.counter && !cur.dataset.animatedOnce) {
      cur.dataset.animatedOnce = "1";
      cur.querySelectorAll("#wrapped-total-num, [data-count-to]").forEach((numEl) => {
        const tgt = numEl.dataset.countTo ? Number(numEl.dataset.countTo) : state.data.stats.total_messages;
        animateCounter(numEl, tgt);
      });
    }
    if (meta?.meters) {
      cur.querySelectorAll("[data-fill-w]").forEach((el, i) => {
        el.style.width = "0%";
        setTimeout(() => {
          el.style.width = `${el.dataset.fillW}%`;
        }, 120 + i * 70);
      });
    }
    if (typeof meta?.ring === "number") {
      const ringEl = document.getElementById("poy-ring-circle");
      if (ringEl) {
        setTimeout(() => {
          ringEl.style.strokeDashoffset = String(meta.ring);
        }, 140);
      }
    }
    if (meta?.hoursWave) {
      cur.querySelectorAll(".h-col").forEach((col, i) => {
        const bar = col.querySelector(".h-bar");
        bar.style.height = "4px";
        setTimeout(() => {
          bar.style.height = `${col.dataset.hpct}%`;
        }, 70 + i * 18);
      });
    }
    if (meta?.chart) {
      cur.querySelectorAll(".m-col").forEach((col, i) => {
        const bar = col.querySelector(".m-bar");
        bar.style.height = "4px";
        setTimeout(() => {
          bar.style.height = `${col.dataset.h}%`;
        }, 90 + i * 38);
      });
    }
    if (meta?.autoloadSnippets) {
      loadSnippetsObservation();
    }
  }

  function openLightbox(kind) {
    const card = (state.data?.cards || []).find((c) => c.kind === kind);
    if (!card) return;
    document.getElementById("lightbox-img").src = card.preview_url;
    document.getElementById("lightbox-download").onclick = () => triggerDownload(card.download_url, card.filename);
    document.getElementById("lightbox").classList.remove("hidden");
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.resendTimer) {
      clearInterval(state.resendTimer);
      state.resendTimer = null;
    }
  }

  function schedulePoll(ms = 1200) {
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(async () => {
      try {
        handleStatePayload(await apiFetch("api/state"));
      } catch (_) {
        schedulePoll(2200);
      }
    }, ms);
  }

  function enterRecap(payload) {
    stopPolling();
    state.lastSetupPhase = "ready";
    state.data = payload;
    state.snippetsComment = null;
    if (payload.webapp_token) state.runtimeToken = payload.webapp_token;

    document.getElementById("loading-screen").classList.add("hidden");
    document.getElementById("setup-shell").classList.add("hidden");
    document.getElementById("app-shell").classList.remove("hidden");
    buildWrappedSlides(payload);
  }

  function uploadExportFile(file) {
    if (!file) return;
    const nameLower = (file.name || "").toLowerCase();
    if (!nameLower.endsWith(".json") && !nameLower.endsWith(".zip")) {
      showToast("Выберите .json или .zip файл выгрузки");
      return;
    }
    haptic("medium");
    renderProcessingView({ percent: 0, done: 0, total: 0, messages: 0, status_text: `Готовим ${file.name}...` });

    const fd = new FormData();
    fd.append("tz", String(state.selectedTz));
    fd.append("file", file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("api/upload-export"), true);
    for (const [k, v] of Object.entries(apiHeaders())) {
      xhr.setRequestHeader(k, v);
    }
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) {
        const upPct = Math.round((ev.loaded / ev.total) * 100);
        const fill = document.getElementById("proc-fill");
        const stEl = document.getElementById("proc-status");
        if (fill) fill.style.width = `${Math.max(6, upPct)}%`;
        if (stEl) {
          stEl.textContent = upPct >= 100
            ? "Файл передан, разбираем весь 2026 год..."
            : `Загружаем выгрузку: ${upPct}%`;
        }
      }
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || "{}"); } catch (_) {}
      if (xhr.status >= 200 && xhr.status < 300) {
        state.lastSetupPhase = "processing";
        schedulePoll(900);
      } else if (xhr.status === 413) {
        handleStatePayload({ phase: "error", error: data.error || "Файл больше 250 МБ. Сожмите result.json в .zip — архив уменьшит размер в 8–10 раз." });
      } else {
        handleStatePayload({ phase: "error", error: data.error || "Не удалось загрузить файл" });
      }
    };
    xhr.onerror = () => handleStatePayload({ phase: "error", error: "Ошибка сети при передаче файла." });
    xhr.send(fd);
  }

  function renderProcessingView(prog) {
    const setupShell = document.getElementById("setup-shell");
    const stage = document.getElementById("setup-stage");
    document.getElementById("loading-screen").classList.add("hidden");
    document.getElementById("app-shell").classList.add("hidden");
    setupShell.classList.remove("hidden");

    const pct = prog.percent || 0;
    const chatsText = prog.total > 0 ? `${prog.done} из ${prog.total}` : "подготовка";
    const msgsText = fmtNum(prog.messages || 0);

    if (state.lastSetupPhase === "processing" && document.getElementById("proc-card")) {
      document.getElementById("proc-fill").style.width = `${Math.max(6, pct)}%`;
      document.getElementById("proc-stats-line").textContent = `Диалоги: ${chatsText} · Сообщений: ${msgsText}`;
      document.getElementById("proc-status").textContent = prog.status_text || "Читаем все переписки за 2026 год...";
      return;
    }

    state.lastSetupPhase = "processing";
    stage.innerHTML = `
      <div class="frosted-card has-mascot setup-anim" id="proc-card">
        ${mascotSvg("cool")}
        <div class="card-pill">Собираем твой 2026 год</div>
        <h2 class="card-title" style="font-size:26px;">Идёт подсчёт</h2>
        <p id="proc-status" class="card-sub">${escapeHtml(prog.status_text || "Читаем все переписки за весь год...")}</p>

        <div class="progress-track">
          <div id="proc-fill" class="progress-fill" style="width:${Math.max(6, pct)}%;"></div>
        </div>
        <div id="proc-stats-line" style="font-size:12.5px;font-weight:700;color:rgba(255,255,255,0.85);">
          Диалоги: ${escapeHtml(chatsText)} · Сообщений: ${msgsText}
        </div>
        <p class="card-sub" style="font-size:13px;margin-top:14px;">
          Окно можно закрыть — пришлём уведомление в чат, когда всё будет готово.
        </p>
      </div>
      ${
        tg
          ? `<div class="slide-bottom-cta setup-anim">
               <button id="proc-close-btn" class="pill-action-btn">Свернуть и ждать в чате</button>
             </div>`
          : ""
      }
    `;
    document.getElementById("proc-close-btn")?.addEventListener("click", () => tg?.close());
  }

  function renderPhoneNumberStep() {
    stopPolling();
    state.lastSetupPhase = "phone_input";
    const stage = document.getElementById("setup-stage");
    stage.innerHTML = `
      <div class="frosted-card setup-anim">
        <div class="card-pill">${svgIcon("phone", 14)}<span>Вход по номеру</span></div>
        <h2 class="card-title" style="font-size:24px;">Номер телефона</h2>
        <p class="card-sub" style="font-size:13.5px;">Код подтверждения придёт прямо в ваш чат «Telegram».</p>
        <form id="phone-start-form">
          <div class="pwd-row">
            <input id="phone-input" type="tel" inputmode="tel" autocomplete="tel" placeholder="+7 999 123 45 67" required />
          </div>
          <div id="phone-err" class="card-sub" style="color:#fecaca;font-size:13px;"></div>
          <div class="final-links" style="margin-top:16px;">
            <button type="submit" id="phone-submit" class="pill-action-btn">Получить код</button>
            <button type="button" id="phone-back" class="pill-action-btn ghost">Назад</button>
          </div>
          <p class="card-sub" style="font-size:12px;margin-top:12px;">
            Доступ временный: закроем его сразу после подсчёта ваших итогов.
          </p>
        </form>
      </div>
    `;
    setTimeout(() => document.getElementById("phone-input")?.focus(), 80);

    document.getElementById("phone-back")?.addEventListener("click", async () => {
      haptic("light");
      handleStatePayload(await apiFetch("api/state"));
    });

    document.getElementById("phone-start-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const inp = document.getElementById("phone-input");
      const errBox = document.getElementById("phone-err");
      const btn = document.getElementById("phone-submit");
      const rawPhone = inp.value.trim();
      btn.disabled = true;
      errBox.textContent = "Отправляем код...";
      try {
        haptic("medium");
        const res = await apiFetch("api/auth/phone/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ phone: rawPhone, tz: state.selectedTz }),
        });
        handleStatePayload(res);
      } catch (err) {
        errBox.textContent = err.message;
        btn.disabled = false;
      }
    });
  }

  function handleStatePayload(st) {
    if (st.phase === "ready" && st.recap) {
      enterRecap(st.recap);
      return;
    }

    document.getElementById("loading-screen").classList.add("hidden");
    document.getElementById("app-shell").classList.add("hidden");
    document.getElementById("setup-shell").classList.remove("hidden");
    const stage = document.getElementById("setup-stage");

    if (st.phase === "processing") {
      renderProcessingView(st.progress || {});
      schedulePoll(1100);
      return;
    }

    if (st.phase === "phone_code") {
      stopPolling();
      state.lastSetupPhase = "phone_code";
      let waitLeft = st.resend_wait || 0;
      stage.innerHTML = `
        <div class="frosted-card setup-anim">
          <div class="card-pill">${svgIcon("shield", 14)}<span>${escapeHtml(st.phone_masked || "Код входа")}</span></div>
          <h2 class="card-title" style="font-size:24px;">Введите код</h2>
          <p class="card-sub" style="font-size:13.5px;">${escapeHtml(st.delivery_hint || "Код отправлен в чат «Telegram».")}</p>
          <form id="code-form">
            <input id="otp-input" class="otp-input" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="8" placeholder="•••••" required />
            <div id="code-err" class="card-sub" style="color:#fecaca;font-size:13px;">${escapeHtml(st.error || "")}</div>
            <p class="card-sub" style="font-size:12px;">Вводите код только здесь в окне — не пересылайте его в чат боту.</p>
            <div class="final-links" style="margin-top:16px;">
              <button type="submit" id="code-submit" class="pill-action-btn">Подтвердить</button>
              <button type="button" id="code-cancel" class="pill-action-btn ghost">Другой номер</button>
            </div>
          </form>
          <button type="button" id="code-resend-btn" class="link-btn" ${waitLeft > 0 ? "disabled" : ""}>
            ${waitLeft > 0 ? `Отправить снова через ${waitLeft} сек` : "Отправить код ещё раз"}
          </button>
        </div>
      `;
      setTimeout(() => document.getElementById("otp-input")?.focus(), 80);

      const resendBtn = document.getElementById("code-resend-btn");
      if (waitLeft > 0 && resendBtn) {
        state.resendTimer = setInterval(() => {
          waitLeft -= 1;
          if (waitLeft <= 0) {
            clearInterval(state.resendTimer);
            state.resendTimer = null;
            resendBtn.disabled = false;
            resendBtn.textContent = "Отправить код ещё раз";
          } else {
            resendBtn.textContent = `Отправить снова через ${waitLeft} сек`;
          }
        }, 1000);
      }

      resendBtn?.addEventListener("click", async () => {
        resendBtn.disabled = true;
        try {
          handleStatePayload(await apiFetch("api/auth/phone/resend", { method: "POST" }));
          showToast("Код отправлен повторно");
        } catch (err) {
          showToast(err.message);
          resendBtn.disabled = false;
        }
      });

      document.getElementById("code-cancel")?.addEventListener("click", async () => {
        await apiFetch("api/auth/cancel", { method: "POST" }).catch(() => {});
        renderPhoneNumberStep();
      });

      document.getElementById("code-form")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const inp = document.getElementById("otp-input");
        const errBox = document.getElementById("code-err");
        const btn = document.getElementById("code-submit");
        btn.disabled = true;
        errBox.textContent = "Проверяем код...";
        try {
          haptic("medium");
          await apiFetch("api/auth/phone/code", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code: inp.value }),
          });
          inp.value = "";
          handleStatePayload(await apiFetch("api/state"));
        } catch (err) {
          errBox.textContent = err.message;
          btn.disabled = false;
          if (err.message.includes("заново")) {
            setTimeout(async () => handleStatePayload(await apiFetch("api/state")), 1200);
          }
        }
      });
      return;
    }

    if (st.phase === "qr") {
      if (state.lastSetupPhase === "qr" && document.getElementById("qr-img") && st.qr_data_url) {
        const img = document.getElementById("qr-img");
        if (img.src !== st.qr_data_url) img.src = st.qr_data_url;
        const badge = document.getElementById("qr-attempt-badge");
        if (badge) badge.textContent = `QR-код · ${st.attempt || 1} из ${st.max_attempts || 5}`;
        schedulePoll(1400);
        return;
      }
      state.lastSetupPhase = "qr";
      const dlQrHref = st.qr_png_url
        ? `${st.qr_png_url}${tg?.initData ? `&init=${encodeURIComponent(tg.initData)}` : ""}`
        : "";
      stage.innerHTML = `
        <div class="frosted-card setup-anim">
          <div class="card-pill" id="qr-attempt-badge">QR-код · ${st.attempt || 1} из ${st.max_attempts || 5}</div>
          <h2 class="card-title" style="font-size:24px;">Отсканируй в Telegram</h2>
          <p class="card-sub" style="font-size:13.5px;">Настройки → Устройства → Подключить устройство</p>
          <div class="qr-frame">
            ${st.qr_data_url ? `<img id="qr-img" src="${st.qr_data_url}" alt="QR" />` : `<div class="glass-loader"></div>`}
          </div>
          <p class="card-sub" style="font-size:12.5px;margin-top:0;">Вход временный и закроется автоматически сразу после подсчёта.</p>
        </div>
        <div class="final-links setup-anim" style="max-width:300px;margin:16px auto 0;">
          ${dlQrHref ? `<button id="qr-save-btn" class="pill-action-btn">${svgIcon("download", 16)}<span>Сохранить QR</span></button>` : ""}
          <button id="qr-cancel-btn" class="pill-action-btn ghost">Назад</button>
        </div>
      `;
      document.getElementById("qr-save-btn")?.addEventListener("click", () => {
        if (dlQrHref) triggerDownload(dlQrHref, "telegram_qr.png");
      });
      document.getElementById("qr-cancel-btn")?.addEventListener("click", async () => {
        stopPolling();
        await apiFetch("api/auth/qr/cancel", { method: "POST" }).catch(() => {});
        handleStatePayload(await apiFetch("api/state"));
      });
      schedulePoll(1400);
      return;
    }

    if (st.phase === "2fa") {
      stopPolling();
      state.lastSetupPhase = "2fa";
      stage.innerHTML = `
        <div class="frosted-card setup-anim">
          <div class="card-pill">${svgIcon("lock", 14)}<span>Облачный пароль</span></div>
          <h2 class="card-title" style="font-size:24px;">Подтверди вход</h2>
          <p class="card-sub" style="font-size:13.5px;">Введите облачный пароль от двухфакторной защиты Telegram.</p>
          <form id="twofa-form">
            <div class="pwd-row">
              <input id="twofa-input" type="password" placeholder="Пароль" autocomplete="off" required />
              <button type="button" id="twofa-eye" class="circle-icon-btn" style="flex-shrink:0;">${svgIcon("eye", 16)}</button>
            </div>
            <div id="twofa-err" class="card-sub" style="color:#fecaca;font-size:13px;">${escapeHtml(st.error || "")}</div>
            <div class="final-links" style="margin-top:16px;">
              <button type="submit" id="twofa-submit" class="pill-action-btn">Продолжить</button>
              <button type="button" id="twofa-cancel" class="pill-action-btn ghost">Отмена</button>
            </div>
          </form>
        </div>
      `;
      setTimeout(() => document.getElementById("twofa-input")?.focus(), 80);

      document.getElementById("twofa-eye")?.addEventListener("click", () => {
        const inp = document.getElementById("twofa-input");
        inp.type = inp.type === "password" ? "text" : "password";
      });
      document.getElementById("twofa-cancel")?.addEventListener("click", async () => {
        await apiFetch("api/auth/cancel", { method: "POST" }).catch(() => {});
        handleStatePayload(await apiFetch("api/state"));
      });
      document.getElementById("twofa-form")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const inp = document.getElementById("twofa-input");
        const errBox = document.getElementById("twofa-err");
        const btn = document.getElementById("twofa-submit");
        const pwd = inp.value;
        btn.disabled = true;
        errBox.textContent = "Проверяем...";
        try {
          await apiFetch("api/auth/2fa", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ password: pwd }),
          });
          inp.value = "";
          handleStatePayload(await apiFetch("api/state"));
        } catch (err) {
          errBox.textContent = err.message;
          btn.disabled = false;
          if (err.message.includes("заново")) {
            setTimeout(async () => handleStatePayload(await apiFetch("api/state")), 1200);
          }
        }
      });
      return;
    }

    if (st.phase === "error") {
      stopPolling();
      state.lastSetupPhase = "error";
      stage.innerHTML = `
        <div class="frosted-card setup-anim">
          <div class="card-pill">Ошибка</div>
          <h2 class="card-title" style="font-size:24px;">Не удалось завершить</h2>
          <p class="card-sub">${escapeHtml(st.error || "Попробуйте ещё раз чуть позже.")}</p>
          <button id="err-restart-btn" class="pill-action-btn" style="margin-top:16px;">Попробовать снова</button>
        </div>
      `;
      document.getElementById("err-restart-btn")?.addEventListener("click", restartFlow);
      return;
    }

    // Главный онбординг (3 удобных способа)
    stopPolling();
    state.lastSetupPhase = "onboarding";
    if (typeof st.timezone_offset_hours === "number") state.selectedTz = st.timezone_offset_hours;
    const tzOptions = [-5, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((tz) => {
      const sign = tz >= 0 ? "+" : "";
      const sel = tz === state.selectedTz ? "selected" : "";
      return `<option value="${tz}" ${sel}>UTC${sign}${tz}${tz === 3 ? " (Москва)" : ""}</option>`;
    });

    stage.innerHTML = `
      <div class="frosted-card has-mascot setup-anim">
        ${mascotSvg("celebrate")}
        <div class="card-pill">Telegram Wrapped ${st.year || 2026}</div>
        <h1 class="card-title" style="font-size:29px;">Узнай свой ${st.year || 2026} год</h1>
        <p class="card-sub" style="margin-bottom:16px;">Все переписки за год, главные люди и красивые карточки.</p>

        ${
          st.qr_ready
            ? `<button id="start-phone-btn" class="method-btn featured">
                 <span class="method-svg-box">${svgIcon("phone", 20)}</span>
                 <div>
                   <div class="row-title" style="font-size:15px;">Войти по номеру телефона</div>
                   <div class="row-sub">Удобнее всего с телефона — код придёт в Telegram</div>
                 </div>
               </button>
               <button id="start-qr-btn" class="method-btn">
                 <span class="method-svg-box">${svgIcon("qr", 20)}</span>
                 <div>
                   <div class="row-title" style="font-size:15px;">Войти по QR-коду</div>
                   <div class="row-sub">Через камеру со второго устройства или компьютера</div>
                 </div>
               </button>`
            : ""
        }

        <button id="export-pick-btn" class="method-btn">
          <span class="method-svg-box">${svgIcon("upload", 20)}</span>
          <div>
            <div class="row-title" style="font-size:15px;">Загрузить файл истории</div>
            <div class="row-sub">Без входа в аккаунт (.json или .zip до 250 МБ)</div>
          </div>
        </button>
        <input id="export-file-input" type="file" accept=".json,.zip,application/json,application/zip" class="hidden" />

        <div class="tz-inline">
          <span>Часовой пояс</span>
          <select id="tz-select">${tzOptions.join("")}</select>
        </div>

        <button type="button" id="preview-demo-btn" class="link-btn">Посмотреть пример итогов</button>
      </div>
    `;

    document.getElementById("tz-select")?.addEventListener("change", (e) => {
      state.selectedTz = Number(e.target.value);
    });
    document.getElementById("start-phone-btn")?.addEventListener("click", () => {
      haptic("medium");
      renderPhoneNumberStep();
    });
    document.getElementById("start-qr-btn")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      haptic("medium");
      try {
        handleStatePayload(
          await apiFetch("api/auth/qr/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tz: state.selectedTz }),
          })
        );
      } catch (err) {
        btn.disabled = false;
        showToast(err.message);
      }
    });

    const fi = document.getElementById("export-file-input");
    document.getElementById("export-pick-btn")?.addEventListener("click", () => fi?.click());
    fi?.addEventListener("change", () => {
      if (fi.files?.[0]) uploadExportFile(fi.files[0]);
    });

    document.getElementById("preview-demo-btn")?.addEventListener("click", async () => {
      haptic("light");
      try {
        const res = await fetch("api/state?demo=1");
        const demoState = await res.json();
        if (res.ok && demoState.phase === "ready" && demoState.recap) {
          state.localDemo = true;
          enterRecap(demoState.recap);
        }
      } catch (_) {
        showToast("Не удалось открыть пример");
      }
    });
  }

  async function restartFlow() {
    haptic("light");
    stopPolling();
    await apiFetch("api/restart", { method: "POST" }).catch(() => {});
    handleStatePayload(await apiFetch("api/state"));
  }

  async function wipeRecap() {
    stopPolling();
    await apiFetch("api/wipe", { method: "POST" }).catch(() => {});
    showToast("Данные удалены");
    setTimeout(() => tg?.close(), 650);
  }

  async function boot() {
    const loading = document.getElementById("loading-screen");
    const errScreen = document.getElementById("error-screen");
    try {
      handleStatePayload(await apiFetch("api/state"));
    } catch (err) {
      loading.classList.add("hidden");
      document.getElementById("error-message").textContent = err.message;
      errScreen.classList.remove("hidden");
    }
  }

  document.getElementById("chapters-btn").addEventListener("click", () => {
    haptic("light");
    document.getElementById("chapters-modal").classList.remove("hidden");
  });
  document.getElementById("chapters-close").addEventListener("click", () => {
    document.getElementById("chapters-modal").classList.add("hidden");
  });
  document.getElementById("chapters-modal").addEventListener("click", (e) => {
    if (e.target.id === "chapters-modal") e.currentTarget.classList.add("hidden");
  });

  document.getElementById("setup-help-btn").addEventListener("click", () => {
    haptic("light");
    document.getElementById("guide-modal").classList.remove("hidden");
  });
  document.getElementById("guide-close").addEventListener("click", () => {
    document.getElementById("guide-modal").classList.add("hidden");
  });
  document.getElementById("guide-modal").addEventListener("click", (e) => {
    if (e.target.id === "guide-modal") e.currentTarget.classList.add("hidden");
  });

  document.getElementById("setup-close-btn").addEventListener("click", () => tg?.close());
  document.getElementById("wrapped-close-btn").addEventListener("click", () => tg?.close());

  document.getElementById("lightbox-close").addEventListener("click", () => {
    document.getElementById("lightbox").classList.add("hidden");
  });
  document.getElementById("lightbox").addEventListener("click", (e) => {
    if (e.target.id === "lightbox") e.currentTarget.classList.add("hidden");
  });
  document.getElementById("retry-btn").addEventListener("click", boot);

  boot();
})();
