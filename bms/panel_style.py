"""Shared stylesheet of the operator panel ("v2 premium"). Pure presentation: no behaviour lives here.

One design system, defined once and used by every page. The sections below are delimited and assembled
into CSS at the bottom of the module:

  FONTS       bundled Inter / JetBrains Mono (served from /static/fonts, CSP font-src 'self')
  TOKENS      colours, radii, shadows, card gradient, page background
  BASE        reset, typography, links, focus
  COMPONENTS  card, pill, meter (track), badge, chip, nav, segmented filter, rows, table, KPI tile, forms
  PAGES       hero + ring, watch cards + sparkline, machine detail, services, settings, events, gaps
  RESPONSIVE  phone table, tablet and desktop layouts
  MOTION      CSS-only entrance animation; everything is switched off under prefers-reduced-motion

No JavaScript, no remote assets, no data: URLs. Modern-Chrome features (@property count-up,
::details-content, :has()) are progressive enhancement only: without them the page shows the final,
complete static values.
"""

FONTS = """
@font-face{font-family:Inter;font-style:normal;font-weight:400;font-display:swap;src:url(/static/fonts/inter-400.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:500;font-display:swap;src:url(/static/fonts/inter-500.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:600;font-display:swap;src:url(/static/fonts/inter-600.woff2) format("woff2")}
@font-face{font-family:Inter;font-style:normal;font-weight:700;font-display:swap;src:url(/static/fonts/inter-700.woff2) format("woff2")}
@font-face{font-family:"JetBrains Mono";font-style:normal;font-weight:500;font-display:swap;src:url(/static/fonts/jetbrains-mono-500.woff2) format("woff2")}
@font-face{font-family:"JetBrains Mono";font-style:normal;font-weight:600;font-display:swap;src:url(/static/fonts/jetbrains-mono-600.woff2) format("woff2")}
"""

TOKENS = """
/* ===== TOKENS ===== */
:root{color-scheme:dark;--bg:#08090b;--card:#111419;--line:#1d232b;--line2:rgba(255,255,255,.14);--text:#eceff3;--soft:#d6dbe2;
--muted:#8a94a3;--dim:#7e8896;--ok:#3ecf8e;--warn:#f5a524;--crit:#ff6b6b;--link:#9ec5ff;--track:#1a2028;--dash:#252c35;--unk:#5b6573;--nodata:#232a33;
--ok-rgb:62,207,142;--warn-rgb:245,165,36;--crit-rgb:255,107,107;--link-rgb:158,197,255;--unk-rgb:138,148,163;
--card-grad:linear-gradient(180deg,rgba(255,255,255,.05),rgba(255,255,255,.018));
--shadow:inset 0 1px rgba(255,255,255,.06),0 12px 32px -14px rgba(0,0,0,.75);
--shadow-up:inset 0 1px rgba(255,255,255,.09),0 22px 44px -16px rgba(0,0,0,.85);
--r-card:18px;--r-ctl:12px;--r-sm:10px;--tick:80%;
--mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace}
.OK{--cr:var(--ok-rgb)}.WARNING{--cr:var(--warn-rgb)}.CRITICAL{--cr:var(--crit-rgb)}.UNKNOWN,.STALE{--cr:var(--unk-rgb)}
@property --n{syntax:"<integer>";inherits:false;initial-value:0}
"""

BASE = """
/* ===== BASE ===== */
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;color:var(--text);font:15px/1.45 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;font-feature-settings:"tnum" 1;font-variant-numeric:tabular-nums;
background:radial-gradient(900px 520px at 6% -6%,rgba(110,160,255,.12),transparent 62%),radial-gradient(820px 500px at 96% -4%,rgba(245,165,36,.09),transparent 62%),
radial-gradient(1000px 620px at 50% 108%,rgba(62,207,142,.06),transparent 62%),var(--bg);background-attachment:fixed}
a{color:var(--link);text-decoration:none}a:hover{color:#c8ddff}
a:focus-visible,summary:focus-visible,button:focus-visible,select:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.row>summary:focus-visible,a.line:focus-visible,a.kpi:focus-visible,.menu>summary:focus-visible{outline-offset:-2px}
.mtab .mn a:focus-visible{outline:0}.mtab .mn a:focus-visible::after{outline:2px solid var(--link);outline-offset:-2px;border-radius:6px}
.mono{font-family:var(--mono)}
h1{margin:0;font-size:24px;font-weight:600;letter-spacing:-.02em;line-height:1.15}
p{margin:0}.muted{color:var(--muted)}.small{font-size:13px}.note{font-size:13px;color:var(--muted);padding:0 4px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
/* uppercase micro-label: one definition for every caption */
.lbl,.cap,.kn,.wcap,.lab,.mtab thead th{font-size:11.5px;letter-spacing:.14em;font-weight:600;text-transform:uppercase;color:var(--dim)}
footer{color:var(--dim);font-size:12px;padding:8px 4px 0}
main{padding:4px 16px 28px;display:flex;flex-direction:column;gap:14px;max-width:1100px;margin:0 auto}
.ptitle{padding:2px 4px 0}
.dash,.cols{display:flex;flex-direction:column;gap:14px}
.ph{margin:0;font-size:20px;font-weight:600;letter-spacing:-.02em;line-height:1.2;color:var(--text)}
"""

COMPONENTS = """
/* ===== COMPONENTS ===== */
/* card: one surface for every panel */
.card{position:relative;background:var(--card-grad),var(--card);border:1px solid var(--line);border-radius:var(--r-card);box-shadow:var(--shadow);overflow:hidden;min-width:0}
.card.WARNING{border-color:rgba(var(--warn-rgb),.28)}.card.CRITICAL{border-color:rgba(var(--crit-rgb),.32)}
.card.UNKNOWN{border-color:var(--line2);border-style:dashed}
.cap{margin:0;padding:15px 18px 9px}.cap .c{font-family:var(--mono);color:var(--dim);margin-left:8px;letter-spacing:0}
.cap.WARNING{color:var(--warn)}.cap.CRITICAL{color:var(--crit)}
.empty{padding:16px 18px;color:var(--muted);font-size:14px}
/* pill: dot + label, tinted by state; the label always carries the meaning (colour is never alone) */
.pill{display:inline-flex;align-items:center;gap:7px;height:24px;padding:0 11px 0 9px;border-radius:999px;border:1px solid rgba(var(--pr,var(--unk-rgb)),.26);
background:rgba(var(--pr,var(--unk-rgb)),.11);color:rgb(var(--pr,var(--unk-rgb)));font:600 11.5px/1 Inter,system-ui,sans-serif;letter-spacing:.04em;white-space:nowrap;flex:none}
.pill i{width:7px;height:7px;border-radius:50%;background:currentColor;flex:none}
.pill.OK{--pr:var(--ok-rgb)}.pill.WARNING{--pr:var(--warn-rgb)}.pill.CRITICAL{--pr:var(--crit-rgb)}
.pill.UNKNOWN,.pill.STALE{--pr:var(--unk-rgb);color:#b3bcc9}.pill.UNKNOWN i,.pill.STALE i,.pill.GAP i{background:transparent;border:1.5px dashed currentColor}
.pill.CLOSED,.pill.DISABLED{--pr:var(--unk-rgb);color:#b3bcc9}.pill.CLOSED i,.pill.DISABLED i{background:transparent;border:1.5px solid currentColor}
.pill.GAP{--pr:var(--unk-rgb);color:#b3bcc9;border-style:dashed}
.live{display:inline-flex;align-items:center;gap:7px;height:24px;padding:0 11px 0 9px;width:max-content;border-radius:999px;font-size:11.5px;color:var(--ok);letter-spacing:.1em;font-weight:600;
background:rgba(var(--ok-rgb),.11);border:1px solid rgba(var(--ok-rgb),.26)}
.live i{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 4px rgba(var(--ok-rgb),.16)}
.live.off{color:#b3bcc9;background:rgba(var(--unk-rgb),.11);border:1px dashed rgba(var(--unk-rgb),.4)}.live.off i{background:transparent;border:1.5px dashed currentColor;box-shadow:none}
/* meter: 5 px track, gradient fill sized by --w (scaleX, CSS-only animation), glow only from WARNING, tick at the 80 % threshold */
.track{position:relative;height:5px;border-radius:3px;background:var(--track)}
.track i{display:block;width:100%;height:100%;border-radius:3px;transform-origin:left center;transform:scaleX(var(--w,0));background:linear-gradient(90deg,#5e8fd6,var(--link))}
.track::after{content:"";position:absolute;left:var(--tick);top:-2px;bottom:-2px;width:1px;background:rgba(255,255,255,.3);border-radius:1px}
.none .track::after{display:none}
.lv-WARNING .track i,.track i.lv-WARNING{background:linear-gradient(90deg,#c27d0b,var(--warn));box-shadow:0 0 10px rgba(var(--warn-rgb),.5)}
.lv-CRITICAL .track i,.track i.lv-CRITICAL{background:linear-gradient(90deg,#d64a4a,var(--crit));box-shadow:0 0 10px rgba(var(--crit-rgb),.55)}
/* status badge: symbol + aria-label, colour never alone */
.b{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;font:700 12px/1 Inter,system-ui,sans-serif;flex:none;color:var(--bg)}
.b.OK{background:var(--ok);box-shadow:0 0 0 3px rgba(var(--ok-rgb),.14)}.b.WARNING{background:var(--warn);box-shadow:0 0 0 3px rgba(var(--warn-rgb),.16)}
.b.CRITICAL{background:var(--crit);box-shadow:0 0 0 3px rgba(var(--crit-rgb),.18)}
.b.UNKNOWN,.b.STALE{background:transparent;color:var(--muted);border:1.5px dashed var(--muted)}
.b.EXPECTED_OFFLINE,.b.MAINTENANCE{background:transparent;color:var(--dim);border:1.5px solid var(--dim)}
.b.CLOSED{background:transparent;color:var(--dim);border:1.5px solid var(--dim);font-weight:600}
.b.GAP{background:transparent;color:var(--muted);border:1.5px dashed var(--dash);font-weight:600}
.state{font-weight:600}.state.OK{color:var(--ok)}.state.WARNING{color:var(--warn)}.state.CRITICAL{color:var(--crit)}
.state.UNKNOWN,.state.STALE,.state.MAINTENANCE,.state.EXPECTED_OFFLINE{color:var(--muted)}
/* icon tile (machine type, section) */
.ico{display:inline-flex;align-items:center;justify-content:center;width:34px;height:34px;flex:none;border-radius:var(--r-sm);color:var(--link);
background:linear-gradient(180deg,rgba(var(--link-rgb),.16),rgba(var(--link-rgb),.06));border:1px solid rgba(var(--link-rgb),.2)}
.ico svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.ico.WARNING{color:var(--warn);background:rgba(var(--warn-rgb),.12);border-color:rgba(var(--warn-rgb),.24)}
.ico.CRITICAL{color:var(--crit);background:rgba(var(--crit-rgb),.12);border-color:rgba(var(--crit-rgb),.26)}
.ico.UNKNOWN,.ico.STALE{color:var(--muted);background:rgba(var(--unk-rgb),.1);border-color:var(--line2)}
.ico.sm{width:30px;height:30px}.ico.sm svg{width:16px;height:16px}
/* navigation: pill container, active item = tinted blue gradient pill */
.top{display:flex;justify-content:space-between;align-items:center;gap:14px;padding:16px 20px;max-width:1100px;margin:0 auto}
.brand{display:flex;align-items:center;gap:10px;min-height:44px;color:var(--text)}.brand:hover{color:var(--text)}
.brand .bt{display:flex;flex-direction:column;line-height:1.15}.brand b{font-weight:600;font-size:15px;letter-spacing:-.01em}
.brand small{font-size:11.5px;color:var(--muted)}
.menu{position:relative}
.menu>summary{list-style:none;cursor:pointer;width:44px;height:44px;display:flex;align-items:center;justify-content:center;background:var(--card-grad),var(--card);border:1px solid var(--line2);border-radius:var(--r-ctl);color:var(--text)}
.menu>summary::-webkit-details-marker{display:none}.menu[open]>summary{border-color:rgba(var(--link-rgb),.4)}
.menu nav{position:absolute;right:0;top:calc(100% + 8px);z-index:9;min-width:250px;background:#12161c;border:1px solid var(--line2);border-radius:16px;padding:6px;box-shadow:0 22px 48px #000d}
nav a{display:flex;justify-content:space-between;align-items:center;gap:12px;min-height:44px;padding:10px 14px;color:var(--soft);border-radius:var(--r-sm);font-weight:500}
nav a:hover{color:var(--text);background:rgba(255,255,255,.05)}
nav a[aria-current]{color:var(--text);font-weight:600;background:linear-gradient(180deg,rgba(var(--link-rgb),.2),rgba(var(--link-rgb),.08));box-shadow:inset 0 0 0 1px rgba(var(--link-rgb),.28)}
nav .n{font:600 12px/18px var(--mono);color:var(--bg);background:#9aa4b2;border-radius:9px;padding:0 7px}
nav .n.CRITICAL{background:var(--crit)}nav .n.WARNING{background:var(--warn)}
.deskn{display:none}
/* segmented filter (CSS-only, shown only where :has() works) */
.filter{display:none;position:relative;gap:4px;padding:4px;width:max-content;max-width:100%;background:rgba(255,255,255,.04);border:1px solid var(--line);border-radius:999px}
.filter label{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:0 16px;border-radius:999px;color:var(--soft);font-size:14px;font-weight:500;cursor:pointer}
.filter label b{font:600 12px var(--mono);color:var(--dim)}
.filter input:checked+label{color:var(--text);font-weight:600;background:linear-gradient(180deg,rgba(var(--link-rgb),.2),rgba(var(--link-rgb),.08));box-shadow:inset 0 0 0 1px rgba(var(--link-rgb),.28)}
.filter input:focus-visible+label{outline:2px solid var(--link);outline-offset:2px}
.fempty{display:none}
@supports selector(:has(*)){
 .filter{display:flex}
 .wrap:has(#f-warn:checked) tr.mr:is(.OK,.EXPECTED_OFFLINE,.MAINTENANCE){display:none}
 .wrap:has(#f-warn:checked) .fempty{display:block}
}
.wrap{display:flex;flex-direction:column;gap:14px}
/* list rows */
.row,.line{border-top:1px solid var(--line)}.list>:first-child{border-top:0}.cap+.list>:first-child{border-top:1px solid var(--line)}
a.line{color:var(--text)}
.row>summary,.line{display:grid;grid-template-columns:22px minmax(0,1fr) auto;column-gap:12px;align-items:center;padding:13px 18px;list-style:none;min-height:48px;transition:background-color .15s}
.row>summary{cursor:pointer}.row>summary::-webkit-details-marker{display:none}
.row>summary:hover,a.line:hover{background-color:rgba(255,255,255,.035)}.row[open]>summary{background-color:rgba(255,255,255,.05)}
/* severity rows: left-fading tint + 3 px bar */
.row.WARNING>summary,.line.WARNING{box-shadow:inset 3px 0 0 var(--warn);background-image:linear-gradient(90deg,rgba(var(--warn-rgb),.1),transparent 55%)}
.row.CRITICAL>summary,.line.CRITICAL{box-shadow:inset 3px 0 0 var(--crit);background-image:linear-gradient(90deg,rgba(var(--crit-rgb),.12),transparent 55%)}
.row.closed{opacity:.82}
.name{display:block;font-weight:600;overflow-wrap:anywhere;line-height:1.3}
/* subtitles wrap: a reason is never clipped with an ellipsis (disabled plans, gaps, closed incidents) */
.sub{display:block;overflow:visible;text-overflow:clip;white-space:normal;overflow-wrap:anywhere;font-size:13px;color:var(--muted)}
.row.gap .sub,.row.closed .sub{overflow:visible;text-overflow:clip;white-space:normal;overflow-wrap:anywhere}
.age{font:12px var(--mono);color:var(--dim);white-space:nowrap;text-align:right}
.more{padding:4px 18px 16px 52px;font-size:14px}
dl{display:grid;grid-template-columns:minmax(96px,max-content) minmax(0,1fr);gap:6px 16px;margin:6px 0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
.group .names{margin:6px 0 0;padding-left:18px}
.closed .name,.info .name{color:var(--muted)}
/* KPI: header row on a section page, tile on the dashboard */
.kpi{display:flex;align-items:center;flex-wrap:wrap;gap:12px 14px;padding:16px 18px;color:var(--text)}
.kpi>.kl{order:1;flex:1 1 220px}.kpi>.ico{order:0}.kpi>.pill{order:2}.kpi>.strip{order:3}.kpi>.fn{order:4}
.kl{display:flex;flex-direction:column;gap:3px;min-width:0}
.kn{margin:0}
.big{font-family:var(--mono);font-size:26px;font-weight:600;letter-spacing:-.03em;color:var(--text);line-height:1.2;white-space:normal}
.big small{font:500 13px Inter,system-ui,sans-serif;color:var(--muted);margin-left:8px;letter-spacing:0}
.big.WARNING{color:var(--warn)}.big.CRITICAL{color:var(--crit)}.big.UNKNOWN,.big.STALE{color:var(--muted)}
.fn{font-size:12px;color:var(--dim)}
.sumrow{background:none;border:0;box-shadow:none;border-radius:0;overflow:visible;display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.sumrow>.kpi{position:relative;background:var(--card-grad),var(--card);border:1px solid var(--line);border-radius:var(--r-card);box-shadow:var(--shadow);
display:grid;grid-template-columns:auto minmax(0,1fr) auto;grid-template-areas:"ic . pill" "kl kl kl" "strip strip strip" "fn fn fn";align-items:center;gap:10px;padding:16px;transition:transform .2s,box-shadow .2s,border-color .2s}
.sumrow>.kpi>.ico{grid-area:ic}.sumrow>.kpi>.kl{grid-area:kl;order:0}.sumrow>.kpi>.pill{grid-area:pill;justify-self:end}
.sumrow>.kpi>.strip{grid-area:strip}.sumrow>.kpi>.fn{grid-area:fn}
.sumrow>.kpi:hover{border-color:var(--line2);color:var(--text)}
.sumrow .big{font-size:30px}
/* 24 h strip */
.strip{display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex-shrink:0}
.bars{display:flex;gap:2px}.bars i{display:block;width:5px;height:16px;border-radius:2px;background:var(--nodata)}
.bars i.OK{background:var(--ok);opacity:.85}.bars i.WARNING{background:var(--warn)}.bars i.CRITICAL{background:var(--crit)}.bars i.UNKNOWN{background:var(--unk)}
.strip .sc{font-size:10.5px;color:var(--dim);letter-spacing:.1em}
.strip.sm .bars i{width:4px;height:12px}
.sumrow .strip{align-items:stretch;width:100%}.sumrow .bars{width:100%}.sumrow .bars i{flex:1;width:auto;min-width:2px;height:20px}
.sp{display:block;line-height:0;min-width:0}.sp svg{display:block;width:100%;max-width:132px;height:auto}
.h24 .sp{margin-bottom:6px}
/* a mouse needs the sparkline above the row-wide link overlay so its hour tooltips can show; touch keeps the whole row tappable */
@media(hover:hover) and (pointer:fine){.mtab .sp{position:relative;z-index:1}}
/* hero flags: one link per machine that is WARNING/CRITICAL now */
.flags{display:flex;flex-wrap:wrap;gap:0 8px;margin:-2px 0 -6px}
/* the link box is 44 px high (touch target); the visible 32 px pill is drawn by ::before */
.flag{position:relative;isolation:isolate;display:inline-flex;align-items:center;gap:7px;min-height:44px;padding:0 13px 0 10px;font-size:13px;font-weight:600;color:var(--text)}
.flag::before{content:"";position:absolute;inset:6px 0;z-index:-1;border-radius:999px;background:rgba(var(--cr,var(--unk-rgb)),.12);border:1px solid rgba(var(--cr,var(--unk-rgb)),.3)}
.flag i{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;font:700 11px/1 Inter,system-ui,sans-serif;font-style:normal;background:rgb(var(--cr,var(--unk-rgb)));color:var(--bg)}
.flag.WARNING{color:#ffd28a}.flag.CRITICAL{color:#ffb4b4}.flag:hover{color:var(--text)}.flag:hover::before{border-color:rgb(var(--cr,var(--unk-rgb)))}
.flag.more{color:var(--soft);padding-left:13px}
/* dashboard machine list */
.line.ml{grid-template-columns:22px minmax(0,1fr) 132px 74px}.line.ml .mv{font-size:13px;display:flex;flex-direction:column;align-items:flex-end;line-height:1.2}
.line.ml .mv small{font:500 10px Inter,system-ui,sans-serif;letter-spacing:.1em;text-transform:uppercase;color:var(--dim)}
/* the row opened from a link (:target) is highlighted */
.mtab tr{scroll-margin-top:84px}
.mtab tr:target{background-color:rgba(var(--link-rgb),.12);box-shadow:inset 0 0 0 1px rgba(var(--link-rgb),.45)}
.mtab tr:target>:first-child{box-shadow:inset 3px 0 0 var(--link)}
/* table: one line per machine, details open in a separate panel */
.mtab{width:100%;border-collapse:collapse;font-size:14px}
.mtab th,.mtab td{padding:10px 10px;border-top:1px solid var(--line);text-align:left;vertical-align:middle;font-weight:400}
.mtab thead th{border-top:0;padding:14px 10px 10px;white-space:nowrap}
.mtab th:first-child,.mtab td:first-child{padding-left:18px}.mtab th:last-child,.mtab td:last-child{padding-right:18px}
.mtab tbody tr{position:relative;transition:background-color .15s}.mtab tbody tr:hover{background-color:rgba(255,255,255,.035)}.mtab tr.sel{background-color:rgba(var(--link-rgb),.08)}
.mtab tr.WARNING{background-image:linear-gradient(90deg,rgba(var(--warn-rgb),.1),transparent 45%)}.mtab tr.CRITICAL{background-image:linear-gradient(90deg,rgba(var(--crit-rgb),.12),transparent 45%)}
.mtab tr.WARNING>:first-child{box-shadow:inset 3px 0 0 var(--warn)}.mtab tr.CRITICAL>:first-child{box-shadow:inset 3px 0 0 var(--crit)}
.mnw{display:flex;align-items:center;gap:12px;min-width:0}.mnw>span:last-child{min-width:0}
.mtab .mn{min-width:0;max-width:340px}.mtab .mn a{color:var(--text);font-weight:600;overflow-wrap:anywhere;display:inline-block;min-height:20px}
/* 44 px touch target without changing row height: padding grows the box, the negative margin gives the space back */
.mtab .mn a{padding-block:12px;margin-block:-12px;min-width:44px;box-sizing:border-box}
.mtab .mn a::after{content:"";position:absolute;inset:0}.mtab tr.sel .mn a{color:var(--link)}
.mtab .kt{display:none}.mtab .mk{color:var(--muted);white-space:nowrap}
.ms{white-space:nowrap}.ms .b{width:20px;height:20px;font-size:11px;margin-right:7px;vertical-align:middle}.ms .state{font-size:13px}
.tm{display:flex;flex-direction:column;gap:5px;width:70px}.tm .mv{text-align:left}
.na{color:var(--dim);font-size:12px}
.mtab .strip{align-items:flex-start}.mtab .sc{display:none}.mtab thead .num{width:84px}
/* meters (detail panel) */
.meters{display:flex;flex-direction:column;gap:10px}
.mt{display:grid;grid-template-columns:42px minmax(0,1fr) 46px;align-items:center;gap:10px;font-size:12px;color:var(--muted)}
.mv{font:600 12.5px var(--mono);color:var(--soft);text-align:right}
.mt.none .mv,.tm.none .mv{color:var(--dim);font-weight:500}
.mt.none .track,.tm.none .track{background:repeating-linear-gradient(90deg,var(--track) 0 4px,transparent 4px 7px)}
.lv-WARNING .uv,.mv.lv-WARNING{color:var(--warn)}.lv-CRITICAL .uv,.mv.lv-CRITICAL{color:var(--crit)}
/* usage rows */
.use{display:flex;flex-direction:column;gap:8px;padding:13px 18px;border-top:1px solid var(--line)}
.use .ut{display:flex;justify-content:space-between;gap:10px;font-size:13.5px}.use .un{color:var(--soft);overflow-wrap:anywhere}
.use .un span{color:var(--dim)}.use .uv{font-family:var(--mono);font-weight:600;color:var(--link)}
/* forms */
select,button{font:inherit;font-size:14px;background:#161a20;color:var(--text);border:1px solid var(--line2);border-radius:var(--r-ctl);padding:9px 14px;min-height:44px;max-width:100%}
button{cursor:pointer;border-color:rgba(var(--link-rgb),.35);background:linear-gradient(180deg,rgba(var(--link-rgb),.16),rgba(var(--link-rgb),.06))}button:hover{border-color:var(--link)}
form{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.kv{display:flex;justify-content:space-between;align-items:center;gap:12px;min-height:48px;padding:12px 18px;border-top:1px solid var(--line);font-size:14px}
.kv span.ob.WARNING{color:var(--warn);font-weight:600}.card .note#outbox{margin:0;padding:10px 18px 14px;border-top:1px solid var(--line)}
.kv:first-child{border-top:0}.cap+.kv{border-top:1px solid var(--line)}.kv span:first-child{color:var(--muted)}.kv span:last-child{text-align:right;font-weight:500}
"""

PAGES = """
/* ===== PAGES ===== */
/* dashboard hero: status ring + glow + 3 px accent in the worst-state colour */
.hero{padding:20px 22px;display:flex;align-items:center;gap:22px}
.hero .acc{position:absolute;inset:0;pointer-events:none;box-shadow:inset 3px 0 0 rgb(var(--cr));
background:radial-gradient(60% 140% at 0% 50%,rgba(var(--cr),.16),transparent 70%)}
.hero .hx{display:flex;flex-direction:column;gap:8px;min-width:0;position:relative}
.hero h1{font-size:28px}.hero h1.CRITICAL{color:var(--crit)}.hero h1.WARNING{color:var(--warn)}.hero h1.UNKNOWN{color:var(--soft)}
.hero .sub{font-size:13px;color:var(--muted);white-space:normal;overflow:visible;text-overflow:clip;overflow-wrap:anywhere}
.ringbox{position:relative;width:128px;height:128px;flex:none}
.ringbox svg{display:block;width:100%;height:100%;overflow:visible}
.rg{fill:none;stroke-width:9;stroke-linecap:round}
.rg.t{stroke:var(--track)}.rg.OK{stroke:var(--ok)}.rg.WARNING{stroke:var(--warn)}.rg.CRITICAL{stroke:var(--crit)}.rg.UNKNOWN{stroke:var(--unk)}
.rn{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;pointer-events:none}
.rn b{font:600 34px/1 var(--mono);letter-spacing:-.04em;color:var(--text)}.rn small{font-size:12px;color:var(--muted)}
.rn.cu{counter-reset:n var(--n);--n:var(--t)}.rn.cu b{font-size:0}.rn.cu b::before{content:counter(n);font:600 34px/1 var(--mono)}
.gaps{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 18px;border:1px dashed var(--line2);border-radius:var(--r-card);color:var(--muted);font-size:13.5px;min-height:48px}
.gaps:hover{color:var(--soft);background:rgba(255,255,255,.03)}.gaps .go{color:var(--link);white-space:nowrap}
/* dashboard resource cards: equal height per row, graph pinned to the bottom */
.watchbox{display:flex;flex-direction:column;gap:8px}
.watchbox>.wcap{margin:0;padding:4px 4px 0}.watchbox>.wcap .c{font-family:var(--mono);color:var(--dim);margin-left:8px;letter-spacing:0}
.watchbox>.wnote{padding:0 4px;font-size:12.5px;color:var(--muted)}
.watch{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;align-items:stretch}
.watch>.card{display:flex;flex-direction:column}.watch>.card .spark{margin-top:auto}
.watch>.card.WARNING::before,.watch>.card.CRITICAL::before{content:"";position:absolute;inset:0;pointer-events:none;background:radial-gradient(80% 90% at 100% 0%,rgba(var(--cr),.1),transparent 70%)}
.wh{padding:16px 18px 4px;display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.wh .wl{display:flex;flex-direction:column;gap:4px;min-width:0;align-items:flex-start}
.wh .wt{display:block;font-size:16px;font-weight:600;line-height:1.4;max-width:100%;white-space:normal;overflow:visible;overflow-wrap:anywhere;padding:11px 0;margin:-11px 0}
.wh .ws{display:block;font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
.wh .ws.wd{white-space:normal;line-height:1.4}
.wv{flex:none;font-family:var(--mono);font-size:30px;font-weight:600;color:var(--warn);letter-spacing:-.03em;line-height:1.15}.CRITICAL .wv{color:var(--crit)}
.spark{padding:6px 18px 4px}.spark svg{display:block;width:100%;max-width:100%;height:auto}
.axis{display:flex;justify-content:space-between;padding:0 18px 14px;font:11px var(--mono);color:var(--dim)}
.sp-hit{fill:transparent}.sp-hit:hover{fill:rgba(255,255,255,.06)}
/* machine detail */
.mdet{scroll-margin-top:12px}
.dh{display:grid;grid-template-columns:34px minmax(0,1fr) auto;column-gap:12px;align-items:center;padding:16px 18px;border-bottom:1px solid var(--line)}
.dh h2{margin:0;font-size:18px;font-weight:600;letter-spacing:-.01em;overflow-wrap:anywhere}
.dh .hp{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:4px}
.dh .close{display:inline-flex;align-items:center;min-height:44px;padding:0 16px;border:1px solid var(--line2);border-radius:var(--r-ctl);font-size:13px;white-space:nowrap}
.dh .close:hover{border-color:var(--link)}
.db{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;padding:16px 18px 18px}
.dm{display:flex;flex-direction:column;gap:14px}
.dm .mf{display:flex;justify-content:space-between;align-items:flex-end;gap:10px;font-size:12px;color:var(--dim)}
.db dl{margin:0;align-items:baseline}.db form,.db p{margin-top:12px}
/* key/value grid shares the scale of the left column: 12.5 px muted labels, 14 px bolder values (as .kv rows) */
.db dt{font-size:12.5px;line-height:22px;color:var(--muted)}.db dd{font-size:14px;line-height:22px;font-weight:600;color:var(--text)}
.db dd .sub,.db dd .muted{font-weight:400}
.rh{margin:0;font-size:11.5px;letter-spacing:.14em;font-weight:600;text-transform:uppercase;color:var(--dim)}
/* "Zasoby": one card per resource (label + value, meter with ticks, trend, absolute figures, source notes, sparkline) */
.res{display:flex;flex-direction:column;gap:10px}
.rc{display:flex;flex-direction:column;gap:6px;min-width:0;padding:12px 14px;border:1px solid var(--line);border-radius:var(--r-ctl);background:rgba(255,255,255,.025)}
.rc.lv-WARNING{border-color:rgba(var(--warn-rgb),.3)}.rc.lv-CRITICAL{border-color:rgba(var(--crit-rgb),.35)}
.rc .rt{display:flex;justify-content:space-between;align-items:baseline;gap:10px}
.rc .rt .mv{font-size:20px;letter-spacing:-.02em}
.rc .sub{font-size:12.5px;color:var(--muted);line-height:1.4;overflow-wrap:anywhere}.rc .sub.ab{color:var(--soft)}
.db .rn2{margin:2px 0 0;gap:4px 12px}.db .rn2 dt{font-size:12.5px;line-height:1.4;color:var(--muted)}.db .rn2 dd{font-size:12.5px;line-height:1.4;font-weight:400;color:var(--soft)}
.db .th{margin:0;font-size:12.5px;color:var(--muted)}
.rc.none .track{background:repeating-linear-gradient(90deg,var(--track) 0 4px,transparent 4px 7px)}
.dsp{display:flex;flex-direction:column;gap:8px;margin-top:4px}.dsp .dsl{font-size:12px;color:var(--muted)}.dsp .dsl b{font-weight:600;color:var(--soft)}
.dsp svg{display:block;width:100%;max-width:460px;height:auto}
/* service groups */
.sh{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 18px}
.sh .sn{display:flex;align-items:baseline;gap:10px;min-width:0;flex-wrap:wrap}.sh .st{font-weight:600;font-size:15px;overflow-wrap:anywhere}
.sh .ss{font:12.5px var(--mono);color:var(--muted)}.sh h2{margin:0}
/* settings: cards of one row share height and alignment */
.cols>.card{height:100%}
"""

RESPONSIVE = """
/* ===== RESPONSIVE ===== */
@media(min-width:360px){.sumrow{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.sumrow>.kpi{padding:14px}.sumrow .big{font-size:26px}.sumrow .big small{display:block;margin:2px 0 0}}
@media(min-width:600px){
 .watch{grid-template-columns:repeat(2,minmax(0,1fr))}.wh .ws.wd{min-height:2.8em}
 .sumrow{grid-template-columns:repeat(2,minmax(0,1fr))}
}
/* phone: the machine table becomes one compact block per machine (labels from data-l, no JS) */
@media(max-width:699px){
 .line.ml{grid-template-columns:22px minmax(0,1fr) 84px 58px}.line.ml .sp svg{max-width:84px}
 .h24 .sp svg{max-width:160px}
 .mtab thead{display:none}.mtab,.mtab tbody{display:block}
 .mtab tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));column-gap:12px;row-gap:10px;padding:14px 18px;border-top:1px solid var(--line)}
 .mtab tbody tr:first-child{border-top:0}
 .mtab th,.mtab td{display:block;padding:0;border:0}.mtab th:first-child,.mtab td:first-child,.mtab td:last-child{padding:0}
 .mtab tr.WARNING{box-shadow:inset 3px 0 0 var(--warn)}.mtab tr.CRITICAL{box-shadow:inset 3px 0 0 var(--crit)}
 .mtab tr>:first-child{box-shadow:none!important}
 .mtab .mn{grid-column:1/3;max-width:none}.mtab .kt{display:inline}
 .mtab .mk{display:none}.mtab .ms{grid-column:3;text-align:right}.mtab .ms .state{display:none}
 .mtab td[data-l]::before{content:attr(data-l);display:block;font-size:11px;color:var(--muted);margin-bottom:3px;letter-spacing:.06em}
 .db dl{grid-template-columns:minmax(0,38%) minmax(0,1fr)}
 .tm{width:auto}.mtab .h24{grid-column:1/-1}.mtab .strip{flex-direction:row;align-items:center;gap:8px}.mtab .sc{display:inline}
 .more{padding-left:18px}
 .hero{gap:16px;padding:18px}.ringbox{width:104px;height:104px}.rn b,.rn.cu b::before{font-size:28px}.hero h1{font-size:24px}
 .dh{grid-template-columns:34px minmax(0,1fr)}.dh .close{grid-column:1/-1;justify-content:center;margin-top:12px}
}
/* tablet: the table keeps a readable name column (type moves into the subtitle, tighter meters and strip) */
@media(min-width:700px) and (max-width:1019px){
 .mtab thead th:nth-child(2),.mtab td.mk{display:none}.mtab .kt{display:inline}
 .mtab .mn{min-width:210px}.mtab th,.mtab td{padding-left:8px;padding-right:8px}
 .tm{width:56px}.mtab .bars{gap:1px}.mtab .bars i{width:3px}.mtab .strip.sm .bars i{width:3px}
}
@media(min-width:900px){
 .menu{display:none}.deskn{display:flex;gap:0;flex-wrap:nowrap;justify-content:flex-end;min-width:0;padding:4px;background:rgba(255,255,255,.04);border:1px solid var(--line);border-radius:999px}
 .deskn a{min-height:44px;padding:0 11px;gap:7px;font-size:13.5px;border-radius:999px;white-space:nowrap}
 main{padding:8px 20px 36px}
 .dash{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));align-items:start}.dash>.span{grid-column:1/-1}
 .cols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;align-items:stretch}
 .watch{grid-template-columns:repeat(3,minmax(0,1fr))}
 .sumrow{grid-template-columns:repeat(4,minmax(0,1fr))}
 .hero{padding:18px 28px;gap:28px}.ringbox{width:112px;height:112px}.rn b,.rn.cu b::before{font-size:30px}
 /* compact one-line list rows: name and reason side by side */
 .row>summary,.line{padding:11px 18px}
 .nb{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);column-gap:16px;align-items:baseline}
 .more dl{grid-template-columns:minmax(110px,max-content) minmax(0,1fr) minmax(110px,max-content) minmax(0,1fr)}
 .db dl.idl{grid-template-columns:minmax(110px,max-content) minmax(0,1fr)}
 .db{grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:24px}
}
"""


def _row_stagger(limit=12):
    """Entrance delay for the first `limit` rows only (30 ms apart); later rows enter without delay."""
    return "\n".join(f".mtab tbody tr:nth-child({n}),.list>:nth-child({n}){{animation-delay:{(n-1)*30}ms}}" for n in range(1,limit+1))


def _stagger():
    """Entrance delays for the first items of each group (50 ms apart, the rest share one delay)."""
    rules = []
    for sel in ("main>.card,main>.note,main>.wrap,main>.ptitle", ".dash>*", ".cols>*", ".watch>*", ".sumrow>.kpi"):
        parts = [sel.replace(",", f":nth-child({n}),") + f":nth-child({n})" for n in range(1, 8)]
        for n, rule_sel in enumerate(parts, start=1):
            rules.append(f"{rule_sel}{{animation-delay:{(n-1)*50}ms}}")
    return "\n".join(rules)


MOTION = """
/* ===== MOTION (CSS only, under ~1.6 s in total; all of it is off under prefers-reduced-motion) ===== */
@keyframes rise{from{opacity:0;transform:translateY(10px)}}
@keyframes ring{from{stroke-dashoffset:var(--c)}}
@keyframes grow{from{transform:scaleX(0)}}
@keyframes draw{from{stroke-dasharray:1;stroke-dashoffset:1}to{stroke-dasharray:1;stroke-dashoffset:0}}
@keyframes fade{from{opacity:0}}
@keyframes cnt{from{--n:0}}
@keyframes pulse{0%,100%{box-shadow:0 0 0 3px rgba(var(--ok-rgb),.16)}50%{box-shadow:0 0 0 7px rgba(var(--ok-rgb),0)}}
@media(prefers-reduced-motion:no-preference){
 main>.card,main>.note,main>.wrap,main>.ptitle,.dash>:not(.sumrow),.cols>*,.watch>*,.sumrow>.kpi{animation:rise .5s cubic-bezier(.2,.7,.2,1) backwards}
 STAGGER
 .mtab tbody tr,.list>.row,.list>.line{animation:rise .4s cubic-bezier(.2,.7,.2,1) backwards}
 ROWSTAGGER
 .rg:not(.t){animation:ring .9s .25s cubic-bezier(.3,.7,.2,1) backwards}
 .rn.cu{animation:cnt .9s .25s cubic-bezier(.3,.7,.2,1) backwards}
 .track i{animation:grow .7s .3s cubic-bezier(.3,.7,.2,1) backwards}
 .spark .ln,.sp .ln{animation:draw .9s .35s ease-out backwards}.spark .ar,.sp .ar{animation:fade .6s .6s backwards}
 .live:not(.off) i{animation:pulse 2.4s ease-in-out infinite}
 .sumrow>a.kpi:hover{transform:translateY(-3px);box-shadow:var(--shadow-up)}
 /* expanding a <details>: animated where ::details-content exists, instant elsewhere */
 @supports selector(::details-content){
  :root{interpolate-size:allow-keywords}
  .row::details-content{block-size:0;overflow:hidden;transition:block-size .25s ease,content-visibility .25s allow-discrete}
  .row[open]::details-content{block-size:auto}
 }
}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
""".replace("ROWSTAGGER", _row_stagger()).replace("STAGGER", _stagger())

CSS = "".join((FONTS, TOKENS, BASE, COMPONENTS, PAGES, RESPONSIVE, MOTION))
