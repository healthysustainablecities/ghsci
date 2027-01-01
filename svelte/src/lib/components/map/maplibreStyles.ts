// MapLibre's stylesheet travels with the map, not with the app. `?inline` makes it
// a string in the map chunk, so a page that never shows a map (sign-in, admin,
// settings) never downloads it, and nothing render-blocking waits on it. It is
// written into the document once, when the first map module is evaluated, which is
// before any map mounts.
//
// Not a plain `import '….css'`: SvelteKit lists a dynamic import's stylesheet among
// its route's preloads (the toaster's styles were injected for the same reason,
// `vite.config.ts`), so the map's CSS would still count against every route that
// can show a map before it does.
import css from 'maplibre-gl/dist/maplibre-gl.css?inline';

// MapLibre's own buttons, which the phone layout keeps (a narrow screen, or a finger
// on any screen: the `phone` variant of `app.css`): the compass, and the credit's "i",
// which a touch reaches around. In from the corner and apart, so that the reach around
// the "i" stays on the screen and off the compass. Those at the bottom stand, on any screen, over
// what a page puts across the map's foot, `--map-foot` high. Here and not in `app.css`: a page
// without a map ships no map styles.
const PHONE = `
@media (width < 40rem), (pointer: coarse) {
	.maplibregl-ctrl-group button.maplibregl-ctrl-compass { width: 2.75rem; height: 2.75rem; }
	.maplibregl-ctrl-attrib-button::after { content: ''; position: absolute; inset: -0.625rem; }
	.maplibregl-ctrl-bottom-right > .maplibregl-ctrl { margin: 0 0.75rem 0.75rem 0; }
	.maplibregl-ctrl-bottom-left > .maplibregl-ctrl { margin: 0 0 0.75rem 0.75rem; }
}
.maplibregl-ctrl-bottom-left, .maplibregl-ctrl-bottom-right { bottom: var(--map-foot, 0); }`;

if (typeof document !== 'undefined' && !document.querySelector('style[data-maplibre-gl]')) {
	const style = document.createElement('style');
	style.dataset.maplibreGl = '';
	// MapLibre's stylesheet sets `outline: none` on its zoom/compass controls at
	// `.maplibregl-ctrl-group button` (specificity 0,1,1). app.css's forced-colours
	// `:focus-visible` safety net is `!important`, so it beats this regardless of
	// specificity or cascade order — no per-widget override needed here.
	style.textContent = css + PHONE;
	// Ahead of the app's own stylesheets, where `app.css` used to import it, so an
	// app rule that overrides MapLibre still comes later in the cascade.
	document.head.insertBefore(style, document.head.querySelector('link[rel="stylesheet"], style'));
}
