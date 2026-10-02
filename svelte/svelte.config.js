import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
	// Consult https://svelte.dev/docs/kit/integrations
	// for more information about preprocessors
	preprocess: vitePreprocess(),
	kit: {
		// Static build served by FastAPI (`app.frontend`) and, in production, by
		// nginx for the hashed immutable assets. There is no Node server: the app
		// is client-only (`ssr = false` in routes/+layout.ts), so `fallback` is
		// what makes deep links work — every unmatched path gets the shell and
		// the client router takes over.
		//
		// `precompress` is NOT optional here: adapter-node defaulted it to true,
		// adapter-static defaults it to false, so omitting it would silently drop
		// the .br/.gz files nginx serves via gzip_static (2954 KiB -> 885 KiB).
		adapter: adapter({ fallback: 'index.html', precompress: true }),

		// Hash mode, not nonce: a static shell has no per-request server to stamp
		// a nonce, so SvelteKit hashes its own inline bootstrap script at build
		// time and emits the policy as a <meta> tag inside index.html.
		//
		// The API's own strict CSP header still covers /api/*; the SPA response
		// carries only `frame-ancestors 'none'` as a header, because browsers
		// enforce the INTERSECTION of header and meta policies — a header
		// `script-src 'self'` would block the very inline script hashed below.
		// (`frame-ancestors` is ignored in meta, which is why it stays a header.)
		csp: {
			mode: 'hash',
			directives: {
				// Deny by default; every fetch class the app actually uses is
				// enumerated below, so anything omitted (frame, media, prefetch)
				// stays denied instead of inheriting 'self'.
				'default-src': ['none'],
				'script-src': ['self'],
				'script-src-attr': ['none'],
				// CodeMirror 6 injects <style> at runtime via StyleModule, and
				// MapLibre injects its own CSS. Neither can be hashed at build time.
				'style-src': ['self', 'unsafe-inline'],
				// blob:/data: are map glyphs, sprites and canvas output.
				'img-src': ['self', 'data:', 'blob:', 'https://tiles.openfreemap.org'],
				'font-src': ['self', 'data:'],
				// 'self' covers /api, the SSE run stream, PMTiles Range reads and
				// MVT tiles. OpenFreeMap is the app's only external origin
				// (see lib/components/map/basemap.ts) — style JSON, vector tiles,
				// glyphs and sprite JSON all resolve from it.
				'connect-src': ['self', 'https://tiles.openfreemap.org'],
				// MapLibre 6 loads its worker from a same-origin script, so no blob:.
				'worker-src': ['self'],
				'manifest-src': ['self'],
				'form-action': ['self'],
				// app.html has no <base>; 'none' stops an injected one rewriting
				// every relative API and asset URL.
				'base-uri': ['none'],
				'object-src': ['none']
			}
		}
	}
};

export default config;
