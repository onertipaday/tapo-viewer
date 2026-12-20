// Tapo Viewer — Bilingual User Manual (English / Italiano)
// Compiled with Typst 0.15+ -> docs/Tapo_Viewer_Manual_EN_IT.pdf

#let c-ink      = rgb("#0f172a")
#let c-body     = rgb("#1e293b")
#let c-muted    = rgb("#475569")
#let c-subtle   = rgb("#64748b")
#let c-line     = rgb("#cbd5e1")
#let c-line-lt  = rgb("#e2e8f0")
#let c-bg-soft  = rgb("#f8fafc")
#let c-bg-card  = rgb("#f1f5f9")
#let c-dark     = rgb("#11151c")
#let c-dark-2   = rgb("#1e2430")
#let c-dark-3   = rgb("#283142")
#let c-cyan     = rgb("#0e7490")
#let c-cyan-hi  = rgb("#06b6d4")
#let c-cyan-bg  = rgb("#ecfeff")
#let c-cyan-bd  = rgb("#a5f3fc")
#let c-em       = rgb("#047857")
#let c-em-hi    = rgb("#10b981")
#let c-em-bg    = rgb("#ecfdf5")
#let c-em-bd    = rgb("#a7f3d0")
#let c-amber    = rgb("#b45309")
#let c-amber-bg = rgb("#fffbeb")
#let c-amber-bd = rgb("#fde68a")
#let c-red      = rgb("#be123c")
#let c-red-bg   = rgb("#fff1f2")

#set document(
  title: "Tapo Viewer — User Manual / Manuale d'Uso",
  author: "Tapo Viewer Project",
  keywords: ("Tapo Viewer", "Tapo C210", "Tapo C460", "Fedora", "GNOME", "Manual", "Manuale"),
)

#set page(
  paper: "a4",
  margin: (top: 18.5mm, bottom: 17.5mm, left: 15.5mm, right: 15.5mm),
  header-ascent: 7mm,
  footer-descent: 6.5mm,
  header: context {
    if counter(page).get().first() > 1 [
      #set text(size: 7.5pt, fill: c-subtle, font: "Adwaita Sans")
      #grid(
        columns: (1fr, auto),
        align: (left, right),
        [#text(weight: "bold", fill: c-ink)[TAPO VIEWER] #h(4pt) · #h(4pt) User Manual / Manuale d'Uso],
        [v0.3 · Fedora GNOME / Wayland],
      )
      #v(-4pt)
      #line(length: 100%, stroke: 0.5pt + c-line)
    ]
  },
  footer: context {
    if counter(page).get().first() > 1 [
      #line(length: 100%, stroke: 0.5pt + c-line)
      #v(-4pt)
      #set text(size: 7.5pt, fill: c-subtle, font: "Adwaita Sans")
      #grid(
        columns: (1fr, auto, 1fr),
        align: (left, center, right),
        [Tapo C210 & Tapo C460 KIT],
        [#text(weight: "bold", fill: c-cyan)[EN] #h(2pt) / #h(2pt) #text(weight: "bold", fill: c-em)[IT]],
        [Page / Pag. #counter(page).display("1 / 1", both: true)],
      )
    ]
  },
)

#set text(
  font: "Adwaita Sans",
  size: 8.35pt,
  fill: c-body,
  lang: "en",
)

#set par(
  leading: 0.54em,
  spacing: 0.55em,
  justify: false,
)

#set list(spacing: 0.42em, tight: true)
#set enum(spacing: 0.42em, tight: true)

#show raw.where(block: false): it => box(
  fill: c-bg-card,
  stroke: 0.45pt + c-line-lt,
  radius: 2.5pt,
  inset: (x: 3pt, y: 0.7pt),
  outset: (y: 0.8pt),
  text(font: "Adwaita Mono", size: 7.3pt, fill: c-cyan, it.text),
)

// ---------- Reusable Components ----------

#let lang-pill(label, fg, bg, bd) = box(
  fill: bg,
  stroke: 0.6pt + bd,
  radius: 3pt,
  inset: (x: 4.5pt, y: 1.5pt),
  baseline: 15%,
  text(size: 6.8pt, weight: "bold", fill: fg, tracking: 0.6pt)[#label],
)

#let en-tag = lang-pill("EN", c-cyan, c-cyan-bg, c-cyan-bd)
#let it-tag = lang-pill("IT", c-em, c-em-bg, c-em-bd)

#let kbd(key) = box(
  fill: c-bg-card,
  stroke: 0.7pt + c-line,
  radius: 3pt,
  inset: (x: 4.5pt, y: 1.5pt),
  baseline: 15%,
  text(font: "Adwaita Mono", size: 7.6pt, weight: "bold", fill: c-ink)[#key],
)

#let code-chip(txt) = box(
  fill: c-bg-soft,
  stroke: 0.5pt + c-line-lt,
  radius: 2.5pt,
  inset: (x: 3.5pt, y: 1.2pt),
  baseline: 12%,
  text(font: "Adwaita Mono", size: 7.5pt, fill: c-cyan)[#txt],
)

#let section-banner(num, title-en, title-it) = {
  block(
    width: 100%,
    below: 6.5pt,
    breakable: false,
  )[
    #grid(
      columns: (auto, 1fr),
      column-gutter: 9pt,
      align: horizon,
      box(
        fill: c-dark,
        radius: 5pt,
        inset: (x: 7.5pt, y: 4.5pt),
        text(font: "Adwaita Mono", size: 10.5pt, weight: "bold", fill: c-cyan-hi)[#num],
      ),
      [
        #text(size: 12.2pt, weight: "bold", fill: c-ink)[#title-en]
        #linebreak()
        #text(size: 9.2pt, weight: "medium", fill: c-em)[#title-it]
      ],
    )
    #v(-2pt)
    #line(length: 100%, stroke: 1.1pt + c-cyan)
  ]
}

#let sub-heading(en-t, it-t) = block(
  width: 100%,
  above: 7pt,
  below: 3.5pt,
  breakable: false,
)[
  #text(size: 9.1pt, weight: "bold", fill: c-ink)[#en-t]
  #h(5pt)
  #text(size: 8.5pt, fill: c-subtle)[/]
  #h(5pt)
  #text(size: 8.8pt, weight: "semibold", fill: c-em)[#it-t]
]

#let bilingual(en, it, header: true) = block(
  width: 100%,
  breakable: false,
  below: 5pt,
)[
  #grid(
    columns: (1fr, 1fr),
    column-gutter: 12pt,
    box(
      width: 100%,
      inset: (right: 4pt),
    )[
      #if header [#en-tag #v(2pt)]
      #set text(lang: "en")
      #en
    ],
    box(
      width: 100%,
      stroke: (left: 0.75pt + c-line-lt),
      inset: (left: 10pt),
    )[
      #if header [#it-tag #v(2pt)]
      #set text(lang: "it")
      #it
    ],
  )
]

#let callout(kind: "info", title-en: "", title-it: "", en: [], it: []) = {
  let (fg, bg, bd) = if kind == "warn" {
    (c-amber, c-amber-bg, c-amber-bd)
  } else if kind == "safe" {
    (c-em, c-em-bg, c-em-bd)
  } else {
    (c-cyan, c-cyan-bg, c-cyan-bd)
  }
  block(
    width: 100%,
    fill: bg,
    stroke: (left: 2.5pt + fg, rest: 0.6pt + bd),
    radius: (right: 4pt, left: 1.5pt),
    inset: (x: 10pt, y: 7pt),
    breakable: false,
    above: 6pt,
    below: 7pt,
  )[
    #if title-en != "" [
      #text(size: 8.6pt, weight: "bold", fill: fg)[#title-en]
      #h(5pt) #text(size: 8pt, fill: c-subtle)[·] #h(5pt)
      #text(size: 8.5pt, weight: "semibold", fill: fg)[#title-it]
      #v(3pt)
    ]
    #grid(
      columns: (1fr, 1fr),
      column-gutter: 10pt,
      [#set text(size: 8.1pt, lang: "en"); #en],
      [#set text(size: 8.1pt, lang: "it"); #it],
    )
  ]
}

#let pill-badge(txt, fg: white, bg: c-dark-3) = box(
  fill: bg,
  radius: 3pt,
  inset: (x: 4.5pt, y: 1.8pt),
  text(size: 6.8pt, weight: "bold", fill: fg)[#txt],
)

// =====================================================================
// PAGE 1 — COVER PAGE
// =====================================================================

#page(
  margin: (top: 0mm, bottom: 0mm, left: 0mm, right: 0mm),
  header: none,
  footer: none,
)[
  // Top dark editorial hero band
  #box(
    width: 100%,
    height: 144mm,
    fill: gradient.linear(c-dark, c-dark-2, angle: 135deg),
    inset: (x: 20mm, top: 20mm, bottom: 16mm),
  )[
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      [
        #box(
          fill: rgb("#164e63"),
          stroke: 0.7pt + c-cyan-hi,
          radius: 10pt,
          inset: (x: 8pt, y: 3pt),
          text(size: 7.5pt, weight: "bold", fill: rgb("#cffafe"), tracking: 1pt)[
            BILINGUAL EDITION · EDIZIONE BILINGUE  (EN / IT)
          ],
        )
        #v(10pt)
        #text(size: 32pt, weight: "bold", fill: white, tracking: -0.5pt)[Tapo Viewer]
        #v(-2pt)
        #text(size: 14pt, weight: "medium", fill: c-cyan-hi)[User Manual #h(6pt) · #h(6pt) Manuale d'Uso]
        #v(10pt)
        #text(size: 9.8pt, fill: rgb("#cbd5e1"))[
          Native Fedora GNOME / Wayland Desktop Viewer for\
          #text(weight: "bold", fill: white)[TP-Link Tapo C210] (Indoor Wired) & #text(weight: "bold", fill: white)[Tapo C460 KIT] (Outdoor Solar 4K)
        ]
        #v(4pt)
        #text(size: 9.3pt, fill: rgb("#94a3b8"))[
          Applicazione desktop nativa per Fedora GNOME / Wayland per telecamere\
          TP-Link Tapo C210 (interna cablata) e Tapo C460 KIT (esterna solare 4K)
        ]
      ],
      box(
        inset: (left: 8mm),
        image("../data/icons/io.github.onertipaday.TapoViewer.svg", width: 34mm),
      ),
    )

    #v(1fr)
    #line(length: 100%, stroke: 0.6pt + rgb("#334155"))
    #v(6pt)
    #grid(
      columns: (1fr, 1fr, 1fr, 1fr),
      column-gutter: 8pt,
      [
        #text(size: 6.8pt, fill: rgb("#94a3b8"), tracking: 0.8pt)[RELEASE / VERSIONE]
        #linebreak()
        #text(size: 8.8pt, weight: "bold", fill: white)[v0.3.0 (Phase 3)]
      ],
      [
        #text(size: 6.8pt, fill: rgb("#94a3b8"), tracking: 0.8pt)[STACK TECNOLOGICO]
        #linebreak()
        #text(size: 8.8pt, weight: "bold", fill: white)[GTK4 · Adw · GStreamer]
      ],
      [
        #text(size: 6.8pt, fill: rgb("#94a3b8"), tracking: 0.8pt)[HARDWARE DECODING]
        #linebreak()
        #text(size: 8.8pt, weight: "bold", fill: c-em-hi)[NVDEC / VA-API H.264 & 4K H.265]
      ],
      [
        #text(size: 6.8pt, fill: rgb("#94a3b8"), tracking: 0.8pt)[SECURITY / SICUREZZA]
        #linebreak()
        #text(size: 8.8pt, weight: "bold", fill: white)[GNOME Keyring · 0600]
      ],
    )
  ]

  // Lower cover highlights (4 feature pillars + quick visual guide)
  #pad(x: 20mm, top: 14mm, bottom: 14mm)[
    #text(size: 8.2pt, weight: "bold", fill: c-cyan, tracking: 1pt)[KEY CAPABILITIES #h(4pt) · #h(4pt) FUNZIONALITÀ PRINCIPALI]
    #v(7pt)

    #grid(
      columns: (1fr, 1fr),
      column-gutter: 10pt,
      row-gutter: 10pt,
      box(
        width: 100%,
        fill: c-bg-soft,
        stroke: 0.7pt + c-line-lt,
        radius: 6pt,
        inset: 10pt,
      )[
        #pill-badge("C210 · INDOOR WIRED", bg: c-cyan)
        #v(5pt)
        #text(size: 9.4pt, weight: "bold", fill: c-ink)[Always-Ready Live View & PTZ]
        #v(2pt)
        #text(size: 8pt, fill: c-body)[Direct GStreamer RTSP (`stream2` preview, auto-3MP HD in Focus), responsive PTZ pan/tilt, presets, and physical privacy shutter.]
        #v(4pt)
        #text(size: 7.9pt, fill: c-em, style: "italic")[RTSP diretto a bassa latenza (anteprima + 3MP HD in Focus), controllo PTZ, preset e otturatore privacy fisico.]
      ],
      box(
        width: 100%,
        fill: c-bg-soft,
        stroke: 0.7pt + c-line-lt,
        radius: 6pt,
        inset: 10pt,
      )[
        #pill-badge("C460 KIT · SOLAR 4K", bg: c-em)
        #v(5pt)
        #text(size: 9.4pt, weight: "bold", fill: c-ink)[Battery-Safe Click-to-Wake & 4K UHD]
        #v(2pt)
        #text(size: 8pt, fill: c-body)[Zero background polling. Always-visible countdown safety bar, on-demand 4K H.265 upgrade, deep-sleep wake fallback, and real battery/solar telemetry.]
        #v(4pt)
        #text(size: 7.9pt, fill: c-em, style: "italic")[Nessun polling in background. Barra countdown sempre visibile, 4K H.265 su richiesta, risveglio automatico da deep sleep e telemetria batteria/solare.]
      ],
      box(
        width: 100%,
        fill: c-bg-soft,
        stroke: 0.7pt + c-line-lt,
        radius: 6pt,
        inset: 10pt,
      )[
        #pill-badge("HYBRID ROUTING", bg: c-dark-3)
        #v(5pt)
        #text(size: 9.4pt, weight: "bold", fill: c-ink)[Automatic Home LAN & Cloud Relay]
        #v(2pt)
        #text(size: 8pt, fill: c-body)[Detects Home Wi-Fi & network changes automatically. Fast LAN streams at home, seamless Tapo Cloud Relay away — no port forwarding or home server.]
        #v(4pt)
        #text(size: 7.9pt, fill: c-em, style: "italic")[Rileva Wi-Fi di casa e cambi di rete in automatico: LAN veloce in casa, Tapo Cloud Relay fuori casa — senza server domestico o porte aperte.]
      ],
      box(
        width: 100%,
        fill: c-bg-soft,
        stroke: 0.7pt + c-line-lt,
        radius: 6pt,
        inset: 10pt,
      )[
        #pill-badge("SD TIMELINE & MP4", bg: c-amber)
        #v(5pt)
        #text(size: 9.4pt, weight: "bold", fill: c-ink)[SD-Card Recordings & One-Click MP4]
        #v(2pt)
        #text(size: 8pt, fill: c-body)[Browse 14 days of SD clips on both cameras from anywhere, filter motion events, play instantly, or export lossless MP4s to `~/Videos/Tapo/`.]
        #v(4pt)
        #text(size: 7.9pt, fill: c-em, style: "italic")[Sfoglia 14 giorni di registrazioni SD su entrambe le camere ovunque ti trovi, filtra i movimenti, riproduci o salva MP4 in `~/Videos/Tapo/`.]
      ],
    )

    #v(1fr)
    #box(
      width: 100%,
      fill: c-bg-card,
      stroke: 0.6pt + c-line,
      radius: 5pt,
      inset: (x: 11pt, y: 8pt),
    )[
      #grid(
        columns: (auto, 1fr),
        column-gutter: 10pt,
        align: horizon,
        [#en-tag #h(2pt) #it-tag],
        text(size: 8pt, fill: c-muted)[
          *How to read this manual / Come leggere questo manuale:* English instructions appear on the left (#text(fill: c-cyan, weight: "bold")[EN]) and the Italian equivalent on the right (#text(fill: c-em, weight: "bold")[IT]). Diagrams, shortcuts, and reference tables are unified for rapid lookup.
        ],
      )
    ]
  ]
]

// =====================================================================
// PAGE 2 — CONTENTS & SYSTEM ARCHITECTURE
// =====================================================================

#section-banner("00", "Table of Contents", "Indice dei Contenuti")

#box(
  width: 100%,
  fill: c-bg-soft,
  stroke: 0.7pt + c-line-lt,
  radius: 6pt,
  inset: (x: 12pt, y: 9pt),
)[
  #set text(size: 8.6pt)
  #grid(
    columns: (auto, 1fr, 1fr, auto),
    column-gutter: 10pt,
    row-gutter: 5.5pt,
    align: (center, left, left, right),
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[01]], [*Product Overview & Hybrid Architecture*], [#text(fill: c-em)[Panoramica e Architettura Ibrida]], [*p. 2*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[02]], [*Dashboard, Glance Mode & Auto Transport*], [#text(fill: c-em)[Dashboard, Modalità Glance e Trasporto Auto]], [*p. 3*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[03]], [*Focus View, PTZ & C460 4K Battery Guardrails*], [#text(fill: c-em)[Vista Focus, PTZ e Protezione Batteria C460 4K]], [*p. 4*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[04]], [*SD-Card Recordings, MP4 Export & Snapshots*], [#text(fill: c-em)[Registrazioni SD, Esportazione MP4 e Istantanee]], [*p. 5*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[05]], [*First-Time Setup, Preferences & Remote MFA*], [#text(fill: c-em)[Prima Configurazione, Preferenze e MFA Remoto]], [*p. 6*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[06]], [*Keyboard Shortcuts & CLI Reference*], [#text(fill: c-em)[Scorciatoie da Tastiera e Riferimento CLI]], [*p. 7*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[07]], [*Security, Privacy & Storage Architecture*], [#text(fill: c-em)[Sicurezza, Privacy e Archiviazione]], [*p. 7*],
    [#text(font: "Adwaita Mono", weight: "bold", fill: c-cyan)[08]], [*Troubleshooting & Hardware Probe*], [#text(fill: c-em)[Risoluzione Problemi e Diagnostica Hardware]], [*p. 8*],
  )
]

#v(10pt)
#section-banner("01", "Product Overview & Hybrid Architecture", "Panoramica del Prodotto e Architettura Ibrida")

#bilingual(
  [
    *Tapo Viewer* is a lightweight native Linux desktop client engineered specifically for an *asymmetric two-camera setup* on Fedora GNOME / Wayland. Rather than forcing a battery-powered outdoor camera into a continuous RTSP dashboard that drains its battery in days, Tapo Viewer treats each camera according to its physical hardware design.

    At home, video flows over your local Wi-Fi/LAN with hardware GPU decoding (`nvh264dec`, `nvh265dec`, or Intel VA-API). When you leave home—or when requesting *4K UHD* on the C460—the app switches transparently to *Tapo Cloud Relay* through an encrypted loopback MPEG-TS bridge.
  ],
  [
    *Tapo Viewer* è un client desktop nativo Linux progettato specificamente per una *configurazione asimmetrica a due telecamere* su Fedora GNOME / Wayland. Invece di forzare una telecamera esterna a batteria in un flusso RTSP continuo che la scaricherebbe in pochi giorni, Tapo Viewer gestisce ogni telecamera nel rispetto della sua architettura hardware.

    A casa, il video viaggia sulla rete locale con decodifica GPU hardware (`nvh264dec`, `nvh265dec` o Intel VA-API). Quando esci di casa — oppure quando richiedi il *4K UHD* sulla C460 — l'app passa in modo trasparente a *Tapo Cloud Relay* tramite un bridge MPEG-TS locale cifrato.
  ],
)

// Architecture Diagram
#block(
  width: 100%,
  fill: c-bg-soft,
  stroke: 0.8pt + c-line,
  radius: 6pt,
  inset: 10pt,
  above: 4pt,
  below: 8pt,
  breakable: false,
)[
  #text(size: 7.5pt, weight: "bold", fill: c-subtle, tracking: 0.7pt)[HYBRID STREAMING ARCHITECTURE · ARCHITETTURA DI STREAMING IBRIDA]
  #v(6pt)
  #grid(
    columns: (1.15fr, 0.28fr, 1.25fr, 0.28fr, 1.15fr),
    align: center + horizon,
    // Left: Cameras
    stack(
      spacing: 6pt,
      box(width: 100%, fill: c-cyan-bg, stroke: 0.8pt + c-cyan, radius: 5pt, inset: 6.5pt)[
        #text(size: 8pt, weight: "bold", fill: c-cyan)[Tapo C210 (Indoor)]
        #linebreak()
        #text(size: 7pt, fill: c-body)[Always-On Wired · PTZ · Shutter\ `stream2` / `stream1` 3MP + SD Card]
      ],
      box(width: 100%, fill: c-em-bg, stroke: 0.8pt + c-em, radius: 5pt, inset: 6.5pt)[
        #text(size: 8pt, weight: "bold", fill: c-em)[Tapo C460 KIT (Outdoor)]
        #linebreak()
        #text(size: 7pt, fill: c-body)[Battery + Solar · Click-to-Wake\ 720p Sub / 4K H.265 + SD Card]
      ],
    ),
    // Arrow 1
    text(size: 11pt, weight: "bold", fill: c-subtle)[⇄],
    // Middle: Transport Layer
    stack(
      spacing: 6pt,
      box(width: 100%, fill: white, stroke: 0.8pt + c-line, radius: 5pt, inset: 6.5pt)[
        #text(size: 7.8pt, weight: "bold", fill: c-ink)[Home LAN Mode · Rete Locale]
        #linebreak()
        #text(size: 6.9pt, fill: c-muted)[C210: Direct RTSP (554) + ONVIF/pytapo\ C460: Ephemeral `go2rtc` (Sub 720p)]
      ],
      box(width: 100%, fill: white, stroke: 0.8pt + c-cyan-hi, radius: 5pt, inset: 6.5pt)[
        #text(size: 7.8pt, weight: "bold", fill: c-cyan)[Tapo Cloud Relay (TLS + CIPC)]
        #linebreak()
        #text(size: 6.9pt, fill: c-muted)[Remote Away · C460 4K UHD & Deep-Sleep\ SD-Card Playback & MP4 Export]
      ],
    ),
    // Arrow 2
    text(size: 11pt, weight: "bold", fill: c-subtle)[⇄],
    // Right: Desktop App
    box(width: 100%, fill: c-dark, stroke: 0.8pt + c-dark-3, radius: 5pt, inset: 8pt)[
      #text(size: 8.3pt, weight: "bold", fill: white)[Tapo Viewer Desktop]
      #v(2pt)
      #text(size: 6.9pt, fill: c-cyan-hi)[GTK4 + Libadwaita + GStreamer]
      #v(3pt)
      #text(size: 6.8pt, fill: rgb("#cbd5e1"))[
        • GPU Zero-Copy (#text(font: "Adwaita Mono", fill: c-em-hi)[NVDEC] / #text(font: "Adwaita Mono", fill: c-em-hi)[VA-API])\
        • #text(font: "Adwaita Mono", fill: c-cyan-hi)[127.0.0.1] Loopback TS Bridge\
        • GNOME Keyring (#text(font: "Adwaita Mono", fill: c-cyan-hi)[libsecret])\
        • #text(font: "Adwaita Mono", fill: c-cyan-hi)[NetworkMonitor] + #text(font: "Adwaita Mono", fill: c-cyan-hi)[logind]
      ]
    ],
  )
]

// Camera Comparison Table
#set table(
  stroke: (x, y) => if y == 0 { (bottom: 1pt + c-cyan) } else { (bottom: 0.45pt + c-line-lt) },
  inset: (x: 6pt, y: 3.8pt),
  fill: (_, y) => if y == 0 { c-dark } else if calc.odd(y) { white } else { c-bg-soft },
)

#table(
  columns: (1.2fr, 1.55fr, 1.55fr),
  align: (left, left, left),
  [#text(weight: "bold", fill: white, size: 7.8pt)[Feature / Caratteristica]],
  [#text(weight: "bold", fill: c-cyan-hi, size: 7.8pt)[Tapo C210 (Indoor / Interna)]],
  [#text(weight: "bold", fill: c-em-hi, size: 7.8pt)[Tapo C460 KIT (Outdoor / Esterna)]],
  [*Power / Alimentazione*], [Mains wired (always ready) · Cablata sempre attiva], [Battery + Solar panel · Batteria + Pannello solare],
  [*Startup / Avvio*], [Auto-starts live preview · Avvio automatico], [Sleeps until clicked · In sleep fino al clic],
  [*Home LAN Video*], [Direct RTSP (`stream2` → `stream1` 3MP HD)], [On-demand `go2rtc` 720p + Hybrid 4K Cloud],
  [*Remote Cloud Video*], [Tapo Cloud Relay (`VGA` / `HD` H.264)], [Tapo Cloud Relay (`VGA` / *4K UHD H.265*)],
  [*Special Controls*], [PTZ Pan/Tilt, Presets, Physical Privacy Shutter], [Countdown Safety Bar, `+2m`, Real Battery/Solar],
  [*SD Recordings*], [14-day timeline, Play & MP4 export], [14-day timeline (browsable while sleeping)],
)

#pagebreak()

// =====================================================================
// PAGE 3 — INTERFACE GUIDE: DASHBOARD, GLANCE MODE & AUTO TRANSPORT
// =====================================================================

#section-banner("02", "Dashboard, Glance Mode & Auto Transport", "Dashboard, Modalità Glance e Trasporto Automatico")

// Visual Dashboard Wireframe
#block(
  width: 100%,
  fill: c-dark,
  stroke: 1pt + c-dark-3,
  radius: 7pt,
  inset: 8pt,
  below: 8pt,
  breakable: false,
)[
  // HeaderBar Mock
  #box(
    width: 100%,
    fill: c-dark-2,
    radius: 4pt,
    inset: (x: 8pt, y: 5pt),
  )[
    #grid(
      columns: (auto, 1fr, auto),
      align: (left + horizon, center + horizon, right + horizon),
      [#pill-badge("● Auto · Home LAN", bg: c-em) #h(4pt) #text(size: 6.8pt, fill: rgb("#94a3b8"))[▾ Click to switch / Clicca]],
      [#text(size: 8.5pt, weight: "bold", fill: white)[Tapo Viewer]],
      [#pill-badge("Glance ⌃G", bg: c-dark-3) #h(4pt) #pill-badge("⚙ Prefs ⌃,", bg: c-dark-3)],
    )
  ]
  #v(6pt)
  // Two Camera Cards
  #grid(
    columns: (1fr, 1fr),
    column-gutter: 8pt,
    // C210 Live Card
    box(
      width: 100%,
      height: 36mm,
      fill: rgb("#0b1929"),
      stroke: 0.7pt + c-cyan,
      radius: 5pt,
      inset: 7pt,
    )[
      #grid(
        columns: (1fr, auto),
        [#pill-badge("● LIVE · C210 Indoor", bg: c-cyan)],
        [#text(font: "Adwaita Mono", size: 6.6pt, fill: rgb("#94a3b8"))[SUB · LAN]],
      )
      #v(1fr)
      #align(center)[
        #text(size: 7.4pt, fill: rgb("#bae6fd"))[Live RTSP Video Feed · Flusso Video in Diretta]
        #linebreak()
        #text(size: 6.6pt, fill: rgb("#64748b"))[Double-click or press 1 for Focus View · Doppio clic o tasto 1]
      ]
      #v(1fr)
      #align(right)[
        #pill-badge("🕒 SD", bg: c-dark-3) #h(2pt)
        #pill-badge("📷", bg: c-dark-3) #h(2pt)
        #pill-badge("🛡 Privacy", bg: c-dark-3) #h(2pt)
        #pill-badge("⛶ Focus", bg: c-cyan)
      ]
    ],
    // C460 Sleeping Card
    box(
      width: 100%,
      height: 36mm,
      fill: rgb("#141a24"),
      stroke: 0.7pt + rgb("#334155"),
      radius: 5pt,
      inset: 7pt,
    )[
      #grid(
        columns: (1fr, auto),
        [#pill-badge("☾ SLEEPING · C460 Outdoor", bg: c-dark-3)],
        [#pill-badge("🔋 65% · Solar", bg: c-em)],
      )
      #v(1fr)
      #align(center)[
        #text(size: 7.4pt, fill: rgb("#cbd5e1"))[Battery Protected · Batteria Protetta (RAM Preview)]
        #v(3pt)
        #pill-badge("▶ Wake Live View", bg: c-cyan) #h(4pt)
        #pill-badge("🕒 SD Recordings", bg: c-dark-3)
      ]
      #v(1fr)
      #align(center)[
        #text(size: 6.5pt, fill: rgb("#64748b"))[Never auto-wakes on launch · Non si risveglia mai all'avvio]
      ]
    ],
  )
]

#sub-heading("Launching the Application", "Avvio dell'Applicazione")
#bilingual(
  [
    Open *Tapo Viewer* from your GNOME Application Launcher (press #kbd("Super") and type *Tapo Viewer*) or launch it from a terminal. When started without saved camera IPs, it safely enters *Mock Mode* so you can explore the interface before configuring real cameras.

    - *Normal 2-Up Dashboard* (`1280×480`): Side-by-side live indoor C210 and sleeping outdoor C460 cards.
    - *Compact Glance Mode* (#kbd("Ctrl+G"), `680×420`): Slim floating monitor layout designed to sit neatly in a corner of your screen while working.
  ],
  [
    Apri *Tapo Viewer* dal menu delle applicazioni GNOME (premi #kbd("Super") e digita *Tapo Viewer*) oppure da terminale. Se avviata senza IP configurati, l'app entra automaticamente in *Mock Mode* per esplorare l'interfaccia in sicurezza prima di collegare le camere reali.

    - *Dashboard 2-Up Normale* (`1280×480`): Schede affiancate con la C210 interna in diretta e la C460 esterna in standby.
    - *Modalità Glance Compatta* (#kbd("Ctrl+G"), `680×420`): Finestra compatta pensata per restare in un angolo dello schermo mentre lavori.
  ],
)

#sub-heading("Automatic Inside / Outside Home Detection", "Rilevamento Automatico Casa / Fuori Casa")
#bilingual(
  [
    Click the *transport pill* in the top-left corner of the header bar at any time to inspect or override how Tapo Viewer connects:

    1. *Auto (Recommended):* Detects your saved *Home Wi-Fi SSID* via `nmcli` and monitors live network switches via `Gio.NetworkMonitor` and laptop resume events. At home, it uses low-latency *Home LAN*; away from home (hotspot, office, travel, or VPN without LAN access), it switches automatically to *Tapo Cloud Relay*.
    2. *Home LAN Only:* Forces direct local RTSP and local `go2rtc` (no cloud traffic).
    3. *Tapo Cloud Relay:* Forces encrypted remote relay everywhere—useful for testing remote access from home.
  ],
  [
    Clicca sulla *pillola di connessione* in alto a sinistra nella barra del titolo per verificare o cambiare in ogni momento il trasporto attivo:

    1. *Auto (Consigliato):* Riconosce il *Wi-Fi di casa* salvato tramite `nmcli` e ascolta i cambi di rete (`Gio.NetworkMonitor`) e il risveglio da sospensione. In casa usa la veloce *Home LAN*; fuori casa (hotspot, ufficio, viaggio o VPN che blocca la LAN) passa in automatico a *Tapo Cloud Relay*.
    2. *Home LAN Only:* Forza esclusivamente RTSP locale e `go2rtc` (nessun traffico cloud).
    3. *Tapo Cloud Relay:* Forza il relay remoto cifrato ovunque — utile anche per testare l'accesso remoto da casa.
  ],
)

#callout(
  kind: "safe",
  title-en: "C460 Stays Asleep During Network Changes",
  title-it: "La C460 Resta in Sleep ai Cambi di Rete",
  en: [When switching from home Wi-Fi to mobile hotspot (or resuming your laptop), *Tapo C210* automatically reconnects via the new transport, while *Tapo C460* strictly stays asleep until you explicitly click *Wake Live View*.],
  it: [Al passaggio dal Wi-Fi domestico a un hotspot (o al risveglio del PC), la *Tapo C210* si riconnette automaticamente sul nuovo canale, mentre la *Tapo C460* rimane rigorosamente in sleep fino a un tuo clic su *Wake Live View*.],
)

#pagebreak()

// =====================================================================
// PAGE 4 — FOCUS VIEW, PTZ & C460 4K BATTERY GUARDRAILS
// =====================================================================

#section-banner("03", "Focus View, PTZ & C460 4K Battery Guardrails", "Vista Focus, Controllo PTZ e Protezione Batteria C460 4K")

// Focus View HUD Wireframe
#block(
  width: 100%,
  fill: c-dark,
  stroke: 1pt + c-dark-3,
  radius: 7pt,
  inset: 9pt,
  below: 8pt,
  breakable: false,
)[
  #grid(
    columns: (1fr, auto),
    align: (left + horizon, right + horizon),
    [#pill-badge("← Dashboard (Esc)", bg: c-dark-3) #h(4pt) #pill-badge("● Tapo C460 · 4K UHD", bg: c-cyan)],
    // Always-visible C460 safety bar
    box(
      fill: rgb("#3b0d18"),
      stroke: 0.9pt + rgb("#fb7185"),
      radius: 12pt,
      inset: (x: 7pt, y: 3pt),
    )[
      #text(size: 7pt, weight: "bold", fill: rgb("#ffe4e6"))[● LIVE 01:42] #h(5pt)
      #pill-badge("+2m", bg: c-dark-3) #h(3pt)
      #pill-badge("End Live View", bg: c-red)
    ],
  )
  #v(7pt)
  #grid(
    columns: (1fr, auto),
    align: (center + horizon, right + horizon),
    [
      #text(size: 8.5pt, weight: "bold", fill: rgb("#e2e8f0"))[Full-Canvas Hardware-Decoded Video Stage]
      #linebreak()
      #text(size: 7pt, fill: rgb("#94a3b8"))[C210 auto-upgrades to 3MP HD · C460 supports instant SUB (720p) ↔ 4K UHD (3840×2160 H.265)]
    ],
    // PTZ D-pad badge (C210)
    box(
      fill: c-dark-2,
      stroke: 0.6pt + rgb("#475569"),
      radius: 6pt,
      inset: 5pt,
    )[
      #align(center)[
        #text(size: 6.4pt, fill: rgb("#94a3b8"))[C210 PTZ]
        #linebreak()
        #text(font: "Adwaita Mono", size: 7.5pt, weight: "bold", fill: c-cyan-hi)[  ▲\ ◀ ● ▶\   ▼]
      ]
    ],
  )
  #v(5pt)
  #align(center)[
    #box(
      fill: c-dark-2,
      stroke: 0.6pt + rgb("#475569"),
      radius: 12pt,
      inset: (x: 8pt, y: 3.5pt),
    )[
      #text(size: 6.6pt, fill: rgb("#e2e8f0"))[
        *HUD (3s):* #h(4pt)
        📷 Snapshot #text(font: "Adwaita Mono", fill: c-cyan-hi)[[S]] #h(4pt)·#h(4pt)
        🕒 Recordings #text(font: "Adwaita Mono", fill: c-cyan-hi)[[H]] #h(4pt)·#h(4pt)
        🔇 Mute #text(font: "Adwaita Mono", fill: c-cyan-hi)[[M]] #h(4pt)·#h(4pt)
        #text(fill: c-em-hi, weight: "bold")[SUB / 4K UHD] #h(4pt)·#h(4pt)
        🛡 Privacy / Presets #h(4pt)·#h(4pt)
        ⛶ Fullscreen #text(font: "Adwaita Mono", fill: c-cyan-hi)[[F]] #h(4pt)·#h(4pt)
        ℹ Info
      ]
    ]
  ]
]

#sub-heading("Tapo C210 (Indoor): Focus, PTZ, Presets & Privacy Shutter", "Tapo C210 (Interna): Focus, PTZ, Preset e Privacy")
#bilingual(
  [
    Double-click the C210 card or press #kbd("1") to enter *Focus View* (press #kbd("Esc") to return to the 2-up Dashboard).

    - *Automatic 3MP HD Upgrade:* On Home LAN, Focus View automatically switches from `stream2` (preview) to `stream1` (full 3MP HD) and drops back to `stream2` when returning to the grid.
    - *PTZ Pan & Tilt:* Use the floating right-hand D-pad or keyboard #kbd("↑") #kbd("↓") #kbd("←") #kbd("→") / #kbd("W") #kbd("A") #kbd("S") #kbd("D") to move the camera smoothly. Works on both Home LAN and Cloud Relay.
    - *Saved Presets:* Open the *Presets* popover in the bottom HUD to jump straight to your saved camera angles.
    - *Physical Privacy Mode:* Toggle *Privacy* to close the physical C210 lens shutter and hide the video canvas behind a privacy shield.
  ],
  [
    Fai doppio clic sulla scheda C210 oppure premi #kbd("1") per aprire la *Vista Focus* (premi #kbd("Esc") per tornare alla Dashboard).

    - *Passaggio Automatico a 3MP HD:* Su Home LAN, la Vista Focus passa in automatico da `stream2` (anteprima) a `stream1` (3MP HD completo) e ritorna a `stream2` nella griglia.
    - *Movimento PTZ:* Usa il pad direzionale galleggiante a destra oppure i tasti #kbd("↑") #kbd("↓") #kbd("←") #kbd("→") / #kbd("W") #kbd("A") #kbd("S") #kbd("D") per ruotare la telecamera. Funziona sia in LAN che via Cloud Relay.
    - *Preset Salvati:* Apri il menu *Presets* nella barra inferiore per richiamare subito le inquadrature salvate.
    - *Modalità Privacy Fisica:* Attiva *Privacy* per chiudere fisicamente l'otturatore della lente C210 e oscurare la schermata.
  ],
)

#sub-heading("Tapo C460 KIT (Outdoor): Hybrid 4K UHD & Battery Guardrails", "Tapo C460 KIT (Esterna): 4K UHD Ibrido e Sicurezza Batteria")
#bilingual(
  [
    - *Click-to-Wake & Always-Visible Safety Bar:* Clicking *Wake Live View* starts a bounded session (default 2 minutes). The top-right safety bar *never auto-fades*, showing the live countdown, a *+2m* extend button, and a red *End Live View* button that immediately releases the stream so the camera returns to sleep.
    - *Hybrid 4K UHD Even at Home:* While at home, `SUB` (720p) streams locally via ephemeral `go2rtc` for quick wakes. Click *4K UHD* in Focus View to upgrade on demand to full *`3840×2160` H.265* (GPU-decoded via `nvh265dec`) through Tapo Cloud Relay.
    - *Deep-Sleep Wake Fallback:* If the C460 enters deep sleep and drops off local LAN ARP, Tapo Viewer automatically wakes it through Tapo Cloud Relay instead of failing.
    - *Real Battery & Solar Telemetry:* During each active wake, Tapo Viewer reads real *battery percentage* and *solar charging status*—with zero background polling while asleep.
  ],
  [
    - *Click-to-Wake e Barra di Sicurezza Sempre Visibile:* Cliccando *Wake Live View* parte una sessione temporizzata (default 2 minuti). La barra in alto a destra *non scompare mai*: mostra il conto alla rovescia, il tasto *+2m* per estendere e il tasto rosso *End Live View* per chiudere subito lo stream e rimettere la camera in sleep.
    - *4K UHD Ibrido Anche in Casa:* A casa, `SUB` (720p) usa `go2rtc` in locale per risvegli rapidi. Clicca *4K UHD* in Vista Focus per passare su richiesta al pieno *`3840×2160` H.265* (decodifica GPU `nvh265dec`) via Tapo Cloud Relay.
    - *Risveglio da Deep Sleep:* Se la C460 entra in deep sleep e non risponde in LAN, Tapo Viewer la risveglia automaticamente tramite Tapo Cloud Relay.
    - *Telemetria Batteria e Solare Reale:* A ogni risveglio attivo l'app legge *percentuale batteria* e *stato di ricarica solare* reali — zero polling in background durante lo sleep.
  ],
)

#callout(
  kind: "warn",
  title-en: "Automatic Battery Teardown Protection",
  title-it: "Chiusura Automatica Protezione Batteria",
  en: [The C460 stream automatically shuts down and releases all sessions when: (1) the countdown expires, (2) you click *End Live View*, (3) you close the window, or (4) your laptop enters sleep/suspend (`logind PrepareForSleep`).],
  it: [Lo stream C460 si chiude automaticamente liberando ogni sessione quando: (1) scade il countdown, (2) clicchi *End Live View*, (3) chiudi la finestra, oppure (4) il PC va in sospensione (`logind PrepareForSleep`).],
)

#pagebreak()

// =====================================================================
// PAGE 5 — SD-CARD RECORDINGS, MP4 EXPORT & SNAPSHOTS
// =====================================================================

#section-banner("04", "SD-Card Recordings, MP4 Export & Snapshots", "Registrazioni Scheda SD, Esportazione MP4 e Istantanee")

// Recordings Dialog Schematic
#block(
  width: 100%,
  fill: c-bg-soft,
  stroke: 0.9pt + c-line,
  radius: 7pt,
  inset: 9pt,
  below: 8pt,
  breakable: false,
)[
  // Dialog Header
  #box(
    width: 100%,
    fill: c-dark,
    radius: 4pt,
    inset: (x: 8pt, y: 5pt),
  )[
    #grid(
      columns: (auto, 1fr, auto),
      align: (left + horizon, center + horizon, right + horizon),
      [#pill-badge("↻ Refresh", bg: c-dark-3)],
      [#text(size: 8.2pt, weight: "bold", fill: white)[Tapo C210 · SD-Card Recordings]],
      [#pill-badge("📁 ~/Videos/Tapo", bg: c-cyan)],
    )
  ]
  #v(6pt)
  // Filter bar
  #grid(
    columns: (auto, 1fr, auto),
    column-gutter: 8pt,
    align: horizon,
    [#text(size: 7.8pt, weight: "bold", fill: c-ink)[Day:]],
    box(width: 100%, fill: white, stroke: 0.7pt + c-line, radius: 4pt, inset: (x: 7pt, y: 3.5pt))[
      #grid(columns: (1fr, auto), text(size: 7.6pt, fill: c-body)[Sun 20 Dec 2026  (Last 14 days / Ultimi 14 giorni)], text(size: 7.6pt, fill: c-subtle)[▾])
    ],
    box(fill: c-cyan-bg, stroke: 0.7pt + c-cyan, radius: 4pt, inset: (x: 7pt, y: 3.5pt))[
      #text(size: 7.5pt, weight: "bold", fill: c-cyan)[✓ Motion Only]
    ],
  )
  #v(6pt)
  // Sample Clips
  #stack(
    spacing: 4pt,
    box(width: 100%, fill: white, stroke: 0.6pt + c-line-lt, radius: 4pt, inset: (x: 8pt, y: 4.5pt))[
      #grid(
        columns: (1fr, auto, auto),
        column-gutter: 6pt,
        align: horizon,
        [#text(font: "Adwaita Mono", size: 7.8pt, weight: "bold", fill: c-ink)[11:42:10 – 11:43:02] #h(6pt) #pill-badge("Motion · 52s", fg: c-amber, bg: c-amber-bg)],
        [#pill-badge("▶ Play", bg: c-cyan)],
        [#pill-badge("⬇ Save MP4", bg: c-em)],
      )
    ],
    box(width: 100%, fill: white, stroke: 0.6pt + c-line-lt, radius: 4pt, inset: (x: 8pt, y: 4.5pt))[
      #grid(
        columns: (1fr, auto, auto),
        column-gutter: 6pt,
        align: horizon,
        [#text(font: "Adwaita Mono", size: 7.8pt, weight: "bold", fill: c-ink)[09:15:00 – 09:16:28] #h(6pt) #pill-badge("Continuous · 1m 28s", fg: c-muted, bg: c-bg-card)],
        [#pill-badge("▶ Play", bg: c-cyan)],
        [#pill-badge("⬇ Save MP4", bg: c-em)],
      )
    ],
  )
  #v(5pt)
  // Progress bar row
  #grid(
    columns: (1fr, auto),
    column-gutter: 8pt,
    align: horizon,
    [
      #text(size: 6.9pt, fill: c-muted)[Downloading & remuxing clip (MPEG-TS → MP4 via ffmpeg)… 68%]
      #v(2pt)
      #box(width: 100%, height: 4pt, fill: c-line-lt, radius: 2pt)[
        #box(width: 68%, height: 4pt, fill: c-cyan-hi, radius: 2pt)
      ]
    ],
    [#pill-badge("✕ Cancel", bg: c-red)],
  )
]

#sub-heading("Opening the SD-Card Recordings Browser", "Aprire il Browser Registrazioni SD")
#bilingual(
  [
    Both the *Tapo C210* and *Tapo C460 KIT* support browsing and downloading recordings directly from their microSD cards—working identically *inside and outside your home* without any cloud subscription.

    You can open the Recordings dialog in four ways:
    - Press #kbd("H") anywhere in the app (opens recordings for the focused camera, or C210 from the Dashboard).
    - Click the *clock/history icon* in the hover toolbar of either camera card.
    - Click *Recordings* in the Focus View bottom HUD.
    - Click *SD Recordings* directly on the *C460 sleeping card* to inspect clips *without waking live video*.
  ],
  [
    Sia la *Tapo C210* che la *Tapo C460 KIT* permettono di sfogliare e scaricare le registrazioni salvate sulla microSD interna — funzionando allo stesso modo *in casa e fuori casa*, senza alcun abbonamento cloud.

    Puoi aprire la finestra Registrazioni in quattro modi:
    - Premi #kbd("H") da qualsiasi schermata (apre la camera in Focus, o la C210 dalla Dashboard).
    - Clicca l'*icona cronologia/orologio* sulla barra a comparsa di ciascuna scheda camera.
    - Clicca *Recordings* nella barra inferiore della Vista Focus.
    - Clicca *SD Recordings* direttamente sulla *scheda C460 in sleep* per consultare le clip *senza avviare il video live*.
  ],
)

#sub-heading("Filtering, Instant Playback & One-Click MP4 Export", "Filtri, Riproduzione Istantanea ed Esportazione MP4")
#bilingual(
  [
    - *14-Day Calendar Dropdown:* Automatically lists the most recent 14 days that contain recordings on the camera's microSD card.
    - *Motion Only Toggle:* Hides continuous timeline blocks so you see only motion and smart-detection events.
    - *Play:* Streams the clip into an ephemeral file inside `$XDG_RUNTIME_DIR/tapo-viewer/` and opens it immediately in your default GNOME video player—leaving your folders clean.
    - *Save MP4:* Remuxes the camera's stream losslessly via `ffmpeg` (`-c copy`) into `~/Videos/Tapo/` with a timestamped filename (`Camera_YYYYMMDD_HHMMSS.mp4`). Click the folder icon in the dialog header to open `~/Videos/Tapo/`.
    - *Cancel Anytime:* Clicking *Cancel* aborts the transfer cleanly and sends a playback `stop` frame to release the camera slot.
  ],
  [
    - *Menu Calendario 14 Giorni:* Elenca automaticamente gli ultimi 14 giorni contenenti registrazioni sulla microSD della telecamera.
    - *Filtro Motion Only:* Nasconde le registrazioni continue mostrando solo gli eventi di movimento e rilevamento.
    - *Play:* Scarica la clip in un file temporaneo in `$XDG_RUNTIME_DIR/tapo-viewer/` e la apre subito nel lettore video predefinito di GNOME, senza sporcare le tue cartelle.
    - *Save MP4:* Esegue un remux lossless tramite `ffmpeg` (`-c copy`) salvando in `~/Videos/Tapo/` con nome datato (`Camera_YYYYMMDD_HHMMSS.mp4`). L'icona cartella in alto apre subito `~/Videos/Tapo/`.
    - *Annulla in Ogni Momento:* Cliccando *Cancel* il trasferimento si interrompe inviando subito il comando di `stop` alla telecamera.
  ],
)

#sub-heading("Instant Snapshots (PNG)", "Istantanee Rapide (PNG)")
#bilingual(
  [
    Press #kbd("S") (or click the camera icon on a card / Focus HUD) to capture a full-resolution PNG frame directly to #code-chip("~/Pictures/Tapo/"). Snapshots are strictly user-initiated and are never saved inside synced cloud folders.
  ],
  [
    Premi #kbd("S") (o clicca l'icona fotocamera su una scheda o nel Focus HUD) per salvare un fotogramma PNG a piena risoluzione in #code-chip("~/Pictures/Tapo/"). Gli scatti sono sempre manuali e fuori da cartelle sincronizzate.
  ],
)

#pagebreak()

// =====================================================================
// PAGE 6 — PREFERENCES, FIRST-TIME SETUP & REMOTE ACCESS
// =====================================================================

#section-banner("05", "First-Time Setup, Preferences & Remote MFA", "Prima Configurazione, Preferenze e Accesso Remoto MFA")

#bilingual(
  [
    Open *Preferences* anytime by pressing #kbd("Ctrl+,") or clicking the gear icon in the header bar. Preferences are organized into three tabs; changes are saved atomically to `~/.config/tapo-viewer/config.toml` (`0600`), while all passwords and cloud tokens go strictly into *GNOME Keyring*.
  ],
  [
    Apri le *Preferenze* in qualsiasi momento premendo #kbd("Ctrl+,") o cliccando l'icona ingranaggio nella barra superiore. Le impostazioni sono divise in tre schede: la configurazione viene salvata in `~/.config/tapo-viewer/config.toml` (`0600`), mentre password e token finiscono esclusivamente nel *Portachiavi GNOME*.
  ],
)

#sub-heading("Tab 1 · Tapo C210 (Indoor Wired)", "Scheda 1 · Tapo C210 (Interna Cablata)")
#bilingual(
  [
    - *Camera IP / Hostname:* Enter the camera's local IP (or click *Discover C210 on LAN (ONVIF)* for a 2-second scan). Setting a static DHCP reservation on your router is recommended.
    - *Ports:* Defaults are RTSP `554` and ONVIF `2020`.
    - *Camera Account:* Enter the local *Camera Account* username & password created in the Tapo mobile app (*Device Settings → Advanced Settings → Camera Account*).
    - *Test C210 Connection:* Verifies RTSP and control reachability immediately.
  ],
  [
    - *IP / Hostname Camera:* Inserisci l'IP locale della camera (oppure clicca *Discover C210 on LAN (ONVIF)* per una scansione di 2 secondi). È consigliato assegnare un IP statico DHCP sul router.
    - *Porte:* I valori predefiniti sono RTSP `554` e ONVIF `2020`.
    - *Account Telecamera:* Inserisci nome utente e password dell'*Account Telecamera* locale creato nell'app Tapo (*Impostazioni dispositivo → Impostazioni avanzate → Account telecamera*).
    - *Test C210 Connection:* Verifica subito la raggiungibilità RTSP e di controllo.
  ],
)

#sub-heading("Tab 2 · Tapo C460 KIT (Outdoor Battery + Solar)", "Scheda 2 · Tapo C460 KIT (Esterna Batteria + Solare)")
#bilingual(
  [
    - *Camera IP & Adapter:* Enter the C460 local IP and keep *go2rtc (On-Demand Local RTSP)* selected as the local adapter with *720p Sub-stream (`subtype=1`)* for fast, reliable LAN wakes.
    - *Session Countdown Timeout:* Choose `60s`, `120s` *(Recommended)*, `180s`, or `300s` for automatic battery-safe shutdown.
    - *Tapo Cloud Credentials:* Enter your *TP-Link ID email & password* (required by Tapo C460 for encrypted local handshake and Hybrid 4K / Cloud Relay).
  ],
  [
    - *IP Camera e Adapter:* Inserisci l'IP locale della C460 e mantieni *go2rtc (On-Demand Local RTSP)* con *720p Sub-stream (`subtype=1`)* per risvegli LAN rapidi e affidabili.
    - *Timeout Countdown Sessione:* Scegli `60s`, `120s` *(Consigliato)*, `180s` o `300s` per lo spegnimento automatico salva-batteria.
    - *Credenziali Tapo Cloud:* Inserisci *email e password del tuo TP-Link ID* (richieste dalla C460 per l'autenticazione locale cifrata, il 4K Ibrido e il Cloud Relay).
  ],
)

#sub-heading("Tab 3 · General, Home Wi-Fi & Remote Access", "Scheda 3 · Generali, Wi-Fi di Casa e Accesso Remoto")
#bilingual(
  [
    - *Connection Mode:* Select *Auto*, *Home LAN Only*, or *Tapo Cloud Relay*.
    - *Home Wi-Fi SSID:* While connected to your home network, click *Use Current Wi-Fi* so *Auto* mode knows instantly when you are inside vs. outside your house.
    - *Tapo Cloud Account & MFA:* Click *Sign In to Tapo Cloud*. If Two-Factor Authentication (2FA / MFA) is enabled on your TP-Link account, a native *MFA Verification Dialog* pops up—enter the 6-digit code sent to your email or Tapo app. The resulting session token is cached securely in GNOME Keyring.
    - *Mock Mode & Test Scenarios:* Toggle Mock Mode to test C460 edge cases (`delayed_wake`, `auth_failure`, `stall`) safely offline.
  ],
  [
    - *Modalità Connessione:* Scegli *Auto*, *Home LAN Only* o *Tapo Cloud Relay*.
    - *SSID Wi-Fi di Casa:* Quando sei connesso a casa, clicca *Use Current Wi-Fi* così la modalità *Auto* distingue all'istante se sei in casa o fuori casa.
    - *Account Tapo Cloud e MFA:* Clicca *Sign In to Tapo Cloud*. Se sul tuo account TP-Link è attiva la verifica in due passaggi (2FA / MFA), si apre una finestra dedicata: inserisci il codice a 6 cifre ricevuto via email o app Tapo. Il token di sessione viene salvato nel Portachiavi GNOME.
    - *Mock Mode e Scenari Test:* Attiva la modalità simulata per provare offline i casi limite C460 (`delayed_wake`, `auth_failure`, `stall`).
  ],
)

#callout(
  kind: "info",
  title-en: "Important Setup Prerequisites (TP-Link App & VPN)",
  title-it: "Prerequisiti Importanti (App Tapo e VPN)",
  en: [
    *1. Google Sign-In Accounts:* If you originally registered Tapo with Google Sign-In, set a native TP-Link ID password in the Tapo app (*Me → Account → Password*) and enable *Third-Party Compatibility* (*Me → Third-Party Services*).

    *2. Active VPN at Home:* If you run a VPN (e.g., NordVPN) on Fedora, enable LAN discovery (`nordvpn set lan-discovery on`) so Home LAN mode can reach `192.168.x.x`. If LAN is blocked, *Auto* mode safely fails over to Cloud Relay.
  ],
  it: [
    *1. Account creati con Google:* Se hai registrato Tapo con accesso Google, imposta una password nativa TP-Link ID nell'app Tapo (*Io → Account → Password*) e attiva *Compatibilità di terze parti* (*Io → Servizi di terze parti*).

    *2. VPN attiva in casa:* Se usi una VPN su Fedora (es. NordVPN), abilita la scoperta LAN (`nordvpn set lan-discovery on`) per raggiungere la rete `192.168.x.x`. Se la LAN è bloccata, la modalità *Auto* passa comunque al Cloud Relay.
  ],
)

#pagebreak()

// =====================================================================
// PAGE 7 — KEYBOARD SHORTCUTS, CLI REFERENCE & SECURITY ARCHITECTURE
// =====================================================================

#section-banner("06", "Keyboard Shortcuts & CLI Reference", "Scorciatoie da Tastiera e Riferimento CLI")

#table(
  columns: (0.95fr, 1.55fr, 1.55fr),
  align: (left, left, left),
  [#text(weight: "bold", fill: white, size: 7.8pt)[Shortcut / Tasto]],
  [#text(weight: "bold", fill: c-cyan-hi, size: 7.8pt)[Action (English)]],
  [#text(weight: "bold", fill: c-em-hi, size: 7.8pt)[Azione (Italiano)]],
  [#kbd("1") / #kbd("2")], [Focus Tapo C210 (Indoor) or Tapo C460 (Outdoor)], [Apri Vista Focus su Tapo C210 o Tapo C460],
  [#kbd("Esc")], [Return from Focus View to 2-up Dashboard], [Torna dalla Vista Focus alla Dashboard 2-up],
  [#kbd("↑") #kbd("↓") #kbd("←") #kbd("→") / #kbd("WASD")], [Pan & tilt Tapo C210 while in Focus View], [Ruota e inclina la Tapo C210 in Vista Focus],
  [#kbd("S")], [Save PNG snapshot to `~/Pictures/Tapo/`], [Salva istantanea PNG in `~/Pictures/Tapo/`],
  [#kbd("H")], [Open SD-Card Recordings & MP4 Downloader], [Apri Registrazioni SD e Downloader MP4],
  [#kbd("M")], [Mute / unmute audio *(muted by default)*], [Attiva / disattiva audio *(muto di default)*],
  [#kbd("F")], [Toggle fullscreen window], [Attiva / disattiva schermo intero],
  [#kbd("Ctrl+G")], [Toggle compact Glance mode (`680×420`)], [Attiva / disattiva modalità compatta Glance (`680×420`)],
  [#kbd("Ctrl+,")], [Open Preferences dialog], [Apri finestra Preferenze],
)

#v(5pt)
#sub-heading("Command-Line Launch Flags", "Opzioni di Avvio da Terminale")

#table(
  columns: (1.35fr, 1.4fr, 1.4fr),
  align: (left, left, left),
  [#text(weight: "bold", fill: white, size: 7.8pt)[CLI Flag / Opzione]],
  [#text(weight: "bold", fill: c-cyan-hi, size: 7.8pt)[Behavior (EN)]],
  [#text(weight: "bold", fill: c-em-hi, size: 7.8pt)[Comportamento (IT)]],
  [#code-chip("--mode auto|lan|cloud")], [Select transport mode on startup (`auto` default)], [Seleziona il trasporto all'avvio (`auto` predefinito)],
  [#code-chip("--compact")], [Launch directly in compact Glance mode (`680×420`)], [Avvia subito in modalità Glance compatta (`680×420`)],
  [#code-chip("--mock")], [Start deterministic offline C210 + C460 simulator], [Avvia simulatore offline deterministico C210 + C460],
  [#code-chip("--scenario <name>")], [Simulate C460 edge cases (`normal`, `delayed_wake`, `auth_failure`, `zero_byte`, `stall`)], [Simula casi limite C460 (`normal`, `delayed_wake`, `auth_failure`, `zero_byte`, `stall`)],
)

#v(10pt)
#section-banner("07", "Security, Privacy & Storage Architecture", "Sicurezza, Privacy e Archiviazione")

#bilingual(
  [
    Tapo Viewer is built with a *zero-plaintext-secret* architecture. Passwords and cloud tokens are never stored in configuration files, logs, or synced cloud folders (such as Dropbox). All runtime helper processes run with strict Linux process isolation.
  ],
  [
    Tapo Viewer adotta un'architettura *zero segreti in chiaro*. Password e token cloud non vengono mai salvati in file di configurazione, log o cartelle sincronizzate (come Dropbox). Tutti i processi helper girano con isolamento Linux rigoroso.
  ],
)

#table(
  columns: (1.15fr, 1.45fr, 1.5fr),
  align: (left, left, left),
  [#text(weight: "bold", fill: white, size: 7.8pt)[Data / Dati]],
  [#text(weight: "bold", fill: c-cyan-hi, size: 7.8pt)[Location / Percorso]],
  [#text(weight: "bold", fill: c-em-hi, size: 7.8pt)[Protection / Protezione]],
  [*Passwords & Cloud Session*], [GNOME Keyring (`libsecret` · `TapoViewer.Credential`)], [Encrypted OS keyring, separate per-camera keys · Portachiavi cifrato di sistema],
  [*App Configuration*], [`~/.config/tapo-viewer/config.toml`], [`0600` owner-only, strictly zero passwords · Solo proprietario, zero password],
  [*Ephemeral Runtime & Play*], [`$XDG_RUNTIME_DIR/tapo-viewer/`], [`0700` dir, `0600` `go2rtc` config, auto-deleted on exit · Eliminati all'uscita],
  [*Snapshots / Istantanee*], [`~/Pictures/Tapo/`], [Saved only on explicit user action (#kbd("S")) · Solo su richiesta esplicita],
  [*Exported Clips / Video MP4*], [`~/Videos/Tapo/`], [Saved only on explicit *Save MP4* click · Solo su clic *Save MP4*],
  [*C460 Last-Seen Preview*], [RAM only (never written to disk)], [Cleared immediately on exit or privacy · Solo in RAM, mai su disco],
  [*Orphan Process Guard*], [Linux `PR_SET_PDEATHSIG` + process group], [If app crashes or receives `SIGKILL`, `go2rtc` terminates instantly · Nessun processo orfano],
)

#pagebreak()

// =====================================================================
// PAGE 8 — TROUBLESHOOTING & QUICK DIAGNOSTICS
// =====================================================================

#section-banner("08", "Troubleshooting & Quick Diagnostics", "Risoluzione Problemi e Diagnostica Rapida")

#table(
  columns: (1.05fr, 1.5fr, 1.5fr),
  align: (left, left, left),
  [#text(weight: "bold", fill: white, size: 7.8pt)[Symptom / Sintomo]],
  [#text(weight: "bold", fill: c-cyan-hi, size: 7.8pt)[Cause & Solution (EN)]],
  [#text(weight: "bold", fill: c-em-hi, size: 7.8pt)[Causa e Soluzione (IT)]],
  [*Home LAN timeout while VPN is active*], [VPN blocks local `192.168.x.x` routing. Enable LAN discovery (e.g. `nordvpn set lan-discovery on`) or leave transport on *Auto* to use Cloud Relay.], [La VPN blocca la rete `192.168.x.x`. Abilita la scoperta LAN (es. `nordvpn set lan-discovery on`) oppure lascia *Auto* per passare al Cloud Relay.],
  [*C460 takes ~4–6s to wake*], [Normal for battery/solar cameras waking from deep sleep. If LAN ARP expired, Tapo Viewer automatically wakes C460 via Cloud Relay.], [Normale per una camera a batteria che esce dal deep sleep. Se l'ARP locale è scaduto, Tapo Viewer la risveglia in automatico via Cloud Relay.],
  [*C460 4K stalls in LAN-only mode*], [On FW 1.2.2, local `subtype=0` RTSP can stall at 0 frames. Keep LAN subtype on `1` (720p) and use the Focus View *4K UHD* toggle (uses Hybrid Cloud Relay H.265).], [Su FW 1.2.2, `subtype=0` locale può bloccarsi. Mantieni `subtype=1` (720p) in LAN e usa il tasto *4K UHD* in Focus View (usa Cloud Relay Ibrido H.265).],
  [*Cloud login asks for 6-digit code*], [TP-Link Two-Factor Authentication (MFA) is active. Enter the code in the popup dialog; the token is cached in GNOME Keyring so you won't be asked repeatedly.], [La verifica in due passaggi (MFA) TP-Link è attiva. Inserisci il codice nella finestra: il token resta salvato nel Portachiavi GNOME.],
  [*Auth error with Google-linked Tapo account*], [Set a native TP-Link ID password in the mobile Tapo app and enable *Third-Party Compatibility*, then re-save credentials in Preferences.], [Imposta una password nativa TP-Link ID nell'app Tapo mobile, attiva *Compatibilità di terze parti* e salva nuovamente le credenziali nelle Preferenze.],
  [*No sound during live view*], [Audio is intentionally *muted by default* to avoid feedback or surprise noise. Press #kbd("M") or click the speaker icon in Focus View.], [L'audio è *muto per impostazione predefinita* per evitare rientri o rumori improvvisi. Premi #kbd("M") o clicca l'icona altoparlante in Vista Focus.],
  [*Camera IP changed after router reboot*], [Configure static DHCP IP reservations for both camera MAC addresses on your router, or click *Discover C210 on LAN* in Preferences.], [Imposta prenotazioni IP DHCP statiche sul router per i MAC delle due camere, oppure clicca *Discover C210 on LAN* nelle Preferenze.],
  [*Recordings list is empty*], [Verify that a microSD card is inserted and initialized in the Tapo app, and that you are signed into Tapo Cloud in Preferences (*General*).], [Verifica che la microSD sia inserita e inizializzata nell'app Tapo e che l'accesso a Tapo Cloud sia attivo nelle Preferenze (*General*).],
)

#v(8pt)
#sub-heading("Built-In Hardware Probe & Self-Test CLI", "Diagnostica Hardware e Test da Terminale")

#bilingual(
  [
    Tapo Viewer ships with a standalone diagnostic CLI (`tools/tapo_probe.py`) to verify GStreamer hardware decoders (`nvh264dec` / `nvh265dec` / `vaapi`), C210 RTSP + PTZ, and C460 wake/teardown cycles. Credentials are automatically redacted from reports.
  ],
  [
    Tapo Viewer include uno strumento diagnostico dedicato (`tools/tapo_probe.py`) per verificare i decoder hardware GStreamer (`nvh264dec` / `nvh265dec` / `vaapi`), RTSP + PTZ su C210 e i cicli di risveglio/spegnimento C460. Tutte le credenziali sono oscurate nei report.
  ],
)

#block(
  width: 100%,
  fill: c-dark,
  radius: 5pt,
  inset: (x: 10pt, y: 8pt),
  above: 3pt,
  below: 12pt,
  breakable: false,
)[
  #set text(font: "Adwaita Mono", size: 7.7pt, fill: rgb("#e2e8f0"))
  #text(fill: rgb("#64748b"))[\# Launch in Mock Mode (no cameras required) / Avvio in Mock Mode] \
  #text(fill: c-cyan-hi)[tapo-viewer --mock] \
  #v(3pt)
  #text(fill: rgb("#64748b"))[\# Launch forcing Cloud Relay in Glance Mode / Avvio Cloud Relay in modalità Glance] \
  #text(fill: c-cyan-hi)[tapo-viewer --mode cloud --compact] \
  #v(3pt)
  #text(fill: rgb("#64748b"))[\# Run Phase 0 LAN hardware probe / Esegui diagnostica hardware LAN] \
  #text(fill: c-cyan-hi)[PYTHONPATH=src:. /usr/bin/python3 tools/tapo_probe.py --help]
]

#v(1fr)
// Clean Editorial Colophon Footer
#box(
  width: 100%,
  fill: c-bg-soft,
  stroke: (top: 1.5pt + c-cyan, rest: 0.6pt + c-line-lt),
  radius: 5pt,
  inset: 10pt,
)[
  #grid(
    columns: (auto, 1fr, auto),
    column-gutter: 10pt,
    align: (left + horizon, left + horizon, right + horizon),
    image("../data/icons/io.github.onertipaday.TapoViewer.svg", width: 11mm),
    [
      #text(size: 8.6pt, weight: "bold", fill: c-ink)[Tapo Viewer — Bilingual User Manual (EN / IT)]
      #linebreak()
      #text(size: 7.4pt, fill: c-muted)[
        Native Fedora GNOME / Wayland Client · GTK4 + Libadwaita + GStreamer · `io.github.onertipaday.TapoViewer`\
        Tapo Cloud CIPC relay protocol adapted from MIT-licensed `filirnd/topo` · Verified 85/85 automated tests.
      ]
    ],
    [
      #pill-badge("v0.3.0", bg: c-dark)
      #v(2pt)
      #text(size: 7pt, fill: c-subtle)[2026 · EN / IT]
    ],
  )
]
