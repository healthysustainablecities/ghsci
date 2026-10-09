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
//   hidden [element names], shifts {"page:name" or "name": {dx, dy} in mm}.
// Strings are inserted as text, never evaluated as markup.

#let view = json(bytes(sys.inputs.view))
#let layout = yaml("layout.yaml").elements

#set document(title: view.title, author: view.author, keywords: view.keywords)
#set page(width: 210mm, height: 297mm, margin: 0pt)
#set text(
  font: view.fonts,
  fallback: false,
  lang: view.lang,
  region: view.region,
  dir: if view.dir == "rtl" { rtl } else { ltr },
  hyphenate: false,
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
#let text-element(e, body, dx, dy) = {
  let (x1, y1, x2, y2) = e.box
  let x = calc.min(x1, x2) * 1mm + dx
  let w = calc.abs(x2 - x1) * 1mm
  let h = (y2 - y1) * 1mm
  let size = e.size * 1pt
  let styled = text(
    size: size,
    weight: if e.bold { "bold" } else { "regular" },
    style: if e.italic { "italic" } else { "normal" },
    fill: colour(e.fg),
    top-edge: "baseline",
    bottom-edge: "baseline",
    body,
  )
  let inner = block(
    width: w - 2mm,
    align(alignments.at(e.align), par(leading: h, styled)),
  )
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
      // first line only: everything below it is clipped away
      block(width: w - 2mm, height: 0.5 * h + 0.3 * size + 0.35 * size, clip: true,
        move(dy: 0.5 * h + 0.3 * size, inner))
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
    text-element(box, words(body), dx, dy)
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

#let pages = layout.map(e => e.page).dedup().sorted()
#for (index, p) in pages.enumerate() {
  if index > 0 { pagebreak() }
  for e in layout.filter(e => e.page == p).sorted(key: e => (e.priority, e.row)) {
    element(e)
  }
}
