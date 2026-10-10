// A city's shareable card (``ghsci.reports.card``): name, headline whole-city
// figures and the study area's outline on one 800 x 420 pt page.
#let view = json(bytes(sys.inputs.view))
#let ink = rgb("#15181d")
#let muted = rgb("#5b6472")

#set document(title: view.name + " — city card")
#set page(width: 800pt, height: 420pt, margin: (x: 32pt, top: 28pt, bottom: 26pt), fill: white)
// The report's type: DejaVu Sans at 87.5% (the shipped condensed cuts).
#set text(font: "DejaVu Sans", stretch: 87.5%, size: 10pt, fill: ink, lang: "en")
#set par(spacing: 0pt, leading: 0.35em)

#grid(
  columns: (1fr, 220pt),
  column-gutter: 28pt,
  {
    text(size: 8.5pt, fill: muted, weight: "bold", tracking: 0.08em, upper("Healthy & sustainable city indicators"))
    v(10pt)
    block(text(size: 30pt, weight: "bold", view.name))
    if view.meta != "" {
      v(8pt)
      text(size: 11pt, fill: muted, view.meta)
    }
    v(44pt)
    grid(
      columns: (1fr, 1fr),
      column-gutter: 24pt,
      row-gutter: 30pt,
      ..view.stats.map(stat => {
        block(text(size: 26pt, weight: "bold", stat.value))
        v(5pt)
        text(size: 10pt, fill: muted, stat.label)
      }),
    )
  },
  if view.outline {
    align(center + horizon, {
      image("outline.svg", width: 220pt, alt: "Outline of the study area")
      v(4pt)
      text(size: 8.5pt, fill: muted, "Study area")
    })
  },
)

#place(bottom + left, text(size: 8.5pt, fill: muted, view.footer))
