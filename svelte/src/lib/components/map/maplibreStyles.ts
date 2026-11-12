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

// MapLibre's stylesheet sets `outline: none` on its zoom/compass controls at
// `.maplibregl-ctrl-group button` (specificity 0,1,1), which beats app.css's
// forced-colours `:focus-visible` safety net (0,1,0) regardless of cascade
// order. The override travels with MapLibre's own CSS, not app.css, so a page
// with no map ships no `.maplibregl-` rule at all (map-load.spec.ts).
const FORCED_COLORS_FOCUS_OVERRIDE = `
@media (forced-colors: active) {
	.maplibregl-ctrl-group button:focus-visible {
		outline: 2px solid Highlight;
		outline-offset: 2px;
	}
}`;

if (typeof document !== 'undefined' && !document.querySelector('style[data-maplibre-gl]')) {
	const style = document.createElement('style');
	style.dataset.maplibreGl = '';
	style.textContent = css + FORCED_COLORS_FOCUS_OVERRIDE;
	// Ahead of the app's own stylesheets, where `app.css` used to import it, so an
	// app rule that overrides MapLibre still comes later in the cascade.
	document.head.insertBefore(style, document.head.querySelector('link[rel="stylesheet"], style'));
}
