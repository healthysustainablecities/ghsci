// Legacy GHSCI's spatial report, drawn from layout.yaml the way legacy's fpdf2
// FlexTemplate draws its spreadsheet layout (fpdf2 2.8, template.py):
// absolute boxes in mm, elements in priority order (then sheet order).
//
// Every element is placed from the page's top-left corner, also in
// right-to-left reports (where Typst's default anchor would be the right edge).
//
// Input: sys.inputs.view, a JSON view model built by ghsci.reports.view:
//   lang, region, dir, fonts, title, author, keywords, keep_words,
//   texts {element name: string}, images {"page:name" or name: {src, alt}},
//   figures {name: {size, layers, texts, legend}} (see figure-element),
//   hidden [element names], skipped_pages [pages not printed],
//   shifts {"page:name" or "name": {dx, dy} in mm},
//   about {lang, dir, title, items [{label, body}], credits_title, credits [string]}
//   or none.
// Strings are inserted as text, never evaluated as markup.

#let view = json(bytes(sys.inputs.view))
#let layout = yaml("layout.yaml").elements

#set document(title: view.title, author: view.author, keywords: view.keywords)
#set page(width: 210mm, height: 297mm, margin: 0pt)
// Page text is DejaVu Sans Condensed, as in legacy; figure text sets 100%.
#set text(
  font: view.fonts,
  stretch: 87.5%,
  fallback: false,
  lang: view.lang,
  region: view.region,
  dir: if view.dir == "rtl" { rtl } else { ltr },
  hyphenate: false,
  // fpdf2 has no hanging punctuation; Typst's also misplaces the space after
  // a boxed word that ends in a comma in right-aligned text
  overhang: false,
)
#set par(linebreaks: "simple", justify: false)

#let colour(hex) = rgb("#" + hex)
// For right-to-left languages legacy right-aligns what was left-aligned and
// leaves centred and right-aligned text as it is (_utils.py
// mirror_template_alignment, :2226-2236).
#let alignments = if view.dir == "rtl" {
  (L: right, R: right, C: center)
} else {
  (L: left, R: right, C: center)
}

// A text element. fpdf2's multi_cell(w=x2-x1, h=y2-y1): the box height is the
// LINE height and text flows down past y2; 1 mm cell padding left and right;
// each baseline at y + h/2 + 0.3 * font size; a background fills each line.
// multiline false keeps the first line only.
#let text-inner(e, body) = {
  let (x1, y1, x2, y2) = e.box
  let styled = text(
    size: e.size * 1pt,
    weight: if e.bold { "bold" } else { "regular" },
    style: if e.italic { "italic" } else { "normal" },
    fill: colour(e.fg),
    top-edge: "baseline",
    bottom-edge: "baseline",
    body,
  )
  block(
    width: calc.abs(x2 - x1) * 1mm - 2mm,
    align(alignments.at(e.align), par(leading: (y2 - y1) * 1mm, styled)),
  )
}

#let text-element(e, body, dx, dy) = {
  let (x1, y1, x2, y2) = e.box
  let x = calc.min(x1, x2) * 1mm + dx
  let w = calc.abs(x2 - x1) * 1mm
  let h = (y2 - y1) * 1mm
  let size = e.size * 1pt
  let inner = text-inner(e, body)
  let y = y1 * 1mm + dy
  context {
    let lines = calc.round(measure(inner).height / h) + 1
    let shown = if e.multiline { lines } else { 1 }
    // a cut-off line is a translation or value too long for its box: tests
    // query <overflow> and expect none
    if shown < lines { [#metadata(e.name) <overflow>] }
    if e.bg != none {
      place(top + left, dx: x, dy: y, pdf.artifact(rect(width: w, height: shown * h, fill: colour(e.bg))))
    }
    let content = if e.multiline { inner } else {
      // first line only: everything below it is clipped away; the clip
      // starts an em above the box, so accents over capitals are kept
      move(dy: -size, block(width: w - 2mm, height: size + 0.5 * h + 0.3 * size + 0.35 * size,
        clip: true, move(dy: size + 0.5 * h + 0.3 * size, inner)))
    }
    let baseline = if e.multiline { 0.5 * h + 0.3 * size } else { 0pt }
    place(top + left, dx: x + 1mm, dy: y + baseline, if e.at("link", default: none) != none {
      link(e.link, content)
    } else { content })
  }
}

// Legacy's fpdf2 breaks a line only at a space: each word becomes unbreakable,
// so a URL is never split at "/" or ".".
#let words(body) = if view.keep_words and type(body) == str {
  body.split("\n").map(line => line.split(" ").map(w => box(w)).join(" ")).join(linebreak())
} else { body }

#let stroke-width(size) = if size == 0 { 0.1pt } else { size * 1mm }

// The cover's name, country and year are one stack: a name that wraps onto
// more lines moves the cover text under it down by as much, as far as the
// photograph (legacy prints the lines over one another). Called in a context.
#let cover = ("city_name", "country", "year")
#let pushed(e) = {
  let top = e.box.at(1)
  if e.page != 1 or top >= 190 { return 0mm }
  layout.filter(o => o.page == 1 and o.name in cover and o.box.at(1) < top).map(o => {
    let body = view.texts.at(o.name, default: "")
    let h = (o.box.at(3) - o.box.at(1)) * 1mm
    if body == "" { 0mm } else { calc.round(measure(text-inner(o, words(body))).height / h) * h }
  }).sum(default: 0mm)
}

// Figure text, centred on its point as matplotlib's ha/va "center" does (or
// hanging from it, or starting at it), lines 1.2 em apart; a backdrop is
// matplotlib's white box at 40% (pad 0.15 em); a halo its white outline at 50%
// under the text, a decorative copy.
#let anchored(t) = context {
  let side = if t.at("ha", default: "center") == "left" { left } else { center }
  let ink = rgb(t.at("fill", default: "#000000")).transparentize((1 - t.at("opacity", default: 1)) * 100%)
  let set-text(paint, ..style) = box(align(side, text(size: t.size * 1pt, fill: paint, ..style,
    par(leading: 0.2em, t.body))))
  let lines = set-text(ink)
  let body = if t.backdrop {
    box(fill: white.transparentize(60%), inset: 0.15pt * t.size, lines)
  } else { lines }
  let m = measure(body)
  let va = t.at("va", default: "center")
  let rise = if va == "top" { 0pt } else if va == "bottom" { m.height } else { m.height / 2 }
  let shift = if side == left { 0pt } else { m.width / 2 }
  let at(content) = place(top + left, dx: t.x * 1pt - shift, dy: t.y * 1pt - rise, content)
  if t.at("halo", default: false) {
    let halo = white.transparentize(50%)
    at(pdf.artifact(set-text(halo, stroke: 2pt + halo)))
  }
  at(body)
}

// matplotlib's legend for the 25-city reference: a framed row, the marker (a
// line with the median dot) then the text, hung from its top centre.
#let legend(l) = context {
  let body = box(
    fill: white.transparentize(20%), stroke: 1pt + luma(204), radius: 2pt, inset: 4pt,
    stack(dir: ltr, spacing: 8pt,
      box(width: 20pt, height: 1em, pdf.artifact({
        place(left + horizon, line(length: 20pt, stroke: 1.5pt + rgb("#1f1f1f")))
        place(center + horizon, circle(radius: 4.373pt, fill: rgb("#1f1f1f")))
      })),
      text(size: l.size * 1pt, l.body),
    ),
  )
  place(top + left, dx: l.x * 1pt - measure(body).width / 2, dy: l.y * 1pt, body)
}

// A figure. Legacy draws it with matplotlib at twice its size and fpdf2
// stretches the picture into the element's box; here its shapes (text-free
// SVG layers, each a file or inline, in its own box) and its text are laid out
// in the figure's own points, then stretched into the box the same way. A
// layer without alternative text is decoration.
#let figure-element(e, fig, dx, dy) = {
  let (x1, y1, x2, y2) = e.box
  let (w, h) = fig.size
  let drawing = block(width: w * 1pt, height: h * 1pt, {
    // matplotlib's line box: the ascent of "l" and descent of "p" (DejaVu
    // Sans: 0.76 and 0.24 em), lines 1.2 em apart
    set text(stretch: 100%, top-edge: 0.76em, bottom-edge: -0.24em)
    for layer in fig.layers {
      let (x, y, w, h) = layer.box
      let picture = if "svg" in layer {
        image(bytes(layer.svg), format: "svg", width: w * 1pt, height: h * 1pt, fit: "stretch", alt: layer.alt)
      } else {
        image(layer.src, width: w * 1pt, height: h * 1pt, fit: "stretch", alt: layer.alt)
      }
      place(top + left, dx: x * 1pt, dy: y * 1pt,
        if layer.alt == none { pdf.artifact(picture) } else { picture })
    }
    for t in fig.texts { anchored(t) }
    if fig.at("legend", default: none) != none { legend(fig.legend) }
  })
  place(top + left, dx: x1 * 1mm + dx, dy: y1 * 1mm + dy, scale(
    x: (x2 - x1) * 1mm / (w * 1pt) * 100%,
    y: (y2 - y1) * 1mm / (h * 1pt) * 100%,
    origin: top + left,
    reflow: true,
    drawing,
  ))
}

#let element(e) = {
  if e.name in view.hidden { return }
  let shift = view.shifts.at(str(e.page) + ":" + e.name, default: view.shifts.at(e.name, default: (:)))
  let dx = shift.at("dx", default: 0) * 1mm
  let dy = shift.at("dy", default: 0) * 1mm
  let (x1, y1, x2, y2) = e.box
  if e.type == "T" or e.type == "W" {
    let body = view.texts.at(e.name, default: e.at("text", default: none))
    if body == none or body == "" { return }
    let box = if e.type == "W" { e + (box: (x1, y1, 200, y1 + 5)) } else { e }
    if e.page == 1 {
      context {
        let push = pushed(e)
        // tests query <pushed>: the cover text a wrapped name moved, and by how many mm
        if push > 0mm { [#metadata((e.name, push / 1mm)) <pushed>] }
        text-element(box, words(body), dx, dy + push)
      }
    } else { text-element(box, words(body), dx, dy) }
  } else if e.type == "B" {
    place(top + left, dx: calc.min(x1, x2) * 1mm + dx, dy: calc.min(y1, y2) * 1mm + dy, pdf.artifact(rect(
      width: calc.abs(x2 - x1) * 1mm,
      height: calc.abs(y2 - y1) * 1mm,
      fill: if e.bg != none { colour(e.bg) } else { none },
      stroke: stroke-width(e.size) + colour(e.fg),
    )))
  } else if e.type == "L" {
    place(top + left, pdf.artifact(line(
      start: (x1 * 1mm + dx, y1 * 1mm + dy),
      end: (x2 * 1mm + dx, y2 * 1mm + dy),
      stroke: stroke-width(e.size) + colour(e.fg),
    )))
  } else if e.type == "I" and e.name in view.figures {
    figure-element(e, view.figures.at(e.name), dx, dy)
  } else if e.type == "I" {
    let source = view.images.at(str(e.page) + ":" + e.name, default: view.images.at(e.name, default: none))
    if source == none { return }
    let picture = image(
      source.src,
      width: calc.abs(x2 - x1) * 1mm,
      height: calc.abs(y2 - y1) * 1mm,
      fit: "stretch",
      alt: source.alt,
    )
    place(top + left, dx: x1 * 1mm + dx, dy: y1 * 1mm + dy, if source.alt == none { pdf.artifact(picture) } else { picture })
  }
}

#let pages = layout.map(e => e.page).dedup().sorted().filter(p => p not in view.skipped_pages)
#for (index, p) in pages.enumerate() {
  if index > 0 { pagebreak() }
  for e in layout.filter(e => e.page == p).sorted(key: e => (e.priority, e.row)) {
    element(e)
  }
}

// ghsci's own "About these figures" page, after legacy's twelve: how the figures
// were made and from what, then the data credits. Its text flows within margins
// (onto another page if the credits need one) rather than into absolute boxes.
#let about = view.at("about", default: none)
#if about != none {
  page(margin: (x: 14mm, top: 20mm, bottom: 20mm), {
    // a report whose language has not the page's phrases has it in English
    set text(lang: about.lang, region: none, dir: if about.dir == "rtl" { rtl } else { ltr })
    set par(leading: 0.55em, spacing: 0.55em)
    block(below: 6mm, text(size: 14pt, weight: "bold", about.title))
    for item in about.items {
      block(below: 3.5mm, {
        par(text(size: 10pt, weight: "bold", item.label))
        par(text(size: 10pt, item.body))
      })
    }
    block(above: 4mm, below: 3.5mm, text(size: 12pt, weight: "bold", about.credits_title))
    for credit in about.credits {
      block(below: 2.5mm, par(text(size: 9pt, credit)))
    }
  })
}
