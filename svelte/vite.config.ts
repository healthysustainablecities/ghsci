import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { paraglideVitePlugin } from '@inlang/paraglide-js';
import { PlaywrightBrowserProvider, playwright } from '@vitest/browser-playwright';
import devtoolsJson from 'vite-plugin-devtools-json';
import { defineConfig } from 'vitest/config';
import { readFileSync } from 'node:fs';

// 127.0.0.1, NOT localhost: `make dev` starts uvicorn on --host 127.0.0.1, and Node
// resolves `localhost` to ::1 first. Any unrelated process on [::1]:8000 — a container
// publishing the port is the common one — then wins the proxy, and the dev UI silently
// reads THAT server's database while your own API answers on IPv4, unused.
const apiProxyTarget = process.env.GHSCI_API_PROXY_TARGET ?? 'http://127.0.0.1:8000';

// The map colours the PDF report draws with too (`src/ghsci/colours.json`), inlined
// as `__COLOURS__` for `#lib/colours`, for the same reason as the languages below.
const colours: unknown = JSON.parse(
	readFileSync(new URL('../src/ghsci/colours.json', import.meta.url), 'utf-8')
);

// The app's languages and their review status: ONE list, the server's
// (`src/ghsci/i18n/languages.json`), inlined as `__UI_LANGUAGES__`. Read here
// rather than imported, because Vite's dev server does not serve files outside
// this project. The build refuses a language list that disagrees with the
// message catalogue (`project.inlang/settings.json`).
const uiLanguages: { tag: string; status: string }[] = JSON.parse(
	readFileSync(new URL('../src/ghsci/i18n/languages.json', import.meta.url), 'utf-8')
);
const catalogueLocales: string[] = JSON.parse(
	readFileSync(new URL('./project.inlang/settings.json', import.meta.url), 'utf-8')
).locales;
if (uiLanguages.map((l) => l.tag).join() !== catalogueLocales.join()) {
	throw new Error(
		`languages.json (${uiLanguages.map((l) => l.tag)}) and project.inlang locales (${catalogueLocales}) must list the same languages in the same order`
	);
}

// Vitest's Playwright provider finds the test file's iframe by NAME before every
// click, keyboard press and selection (`page.frame('vitest-iframe')`). Every file's
// iframe has that name, and Playwright's Node side learns that the previous file's
// iframe went away only when it gets round to the browser's event. On a loaded box
// (the CI runners share theirs) the lookup returns that removed frame and the
// click fails with "Frame was detached", or finds none and fails with "Cannot find
// vitest-iframe", in whichever file happened to click first.
// vitest-dev/vitest#11876 and #11928, open and unfixed up to 5.2.0-beta.1.
// Asking the page for the iframe ELEMENT and then its frame goes through the
// browser, which knows only the live one: the fix those issues propose.
// Drop this class once the provider resolves the frame that way itself.
class PlaywrightProvider extends PlaywrightBrowserProvider {
	override getCommandsContext(sessionId: string) {
		const context = super.getCommandsContext(sessionId);
		context.frame = async () => {
			const iframe = await context.page.locator('iframe[data-vitest="true"]').elementHandle();
			try {
				const frame = await iframe.contentFrame();
				if (!frame) throw new Error('The test iframe has no frame.');
				return frame;
			} finally {
				await iframe.dispose();
			}
		};
		return context;
	}
}
const playwrightProvider = playwright();

export default defineConfig({
	define: {
		__COLOURS__: JSON.stringify(colours),
		__UI_LANGUAGES__: JSON.stringify(uiLanguages)
	},
	plugins: [
		// i18n: compile inlang messages → #lib/paraglide on dev/build. The locale is
		// resolved client-side: the user's choice, then the browser's languages
		// matched against the released ones, then English (`#lib/i18n/locale.ts`
		// defines the two custom strategies). No URL strategy and no server reroute
		// hook, which a client-only SPA (ssr=false) could not run anyway. A new
		// language is its messages/<locale>.json plus an entry in both
		// project.inlang/settings.json and languages.json.
		paraglideVitePlugin({
			project: './project.inlang',
			outdir: './src/lib/paraglide',
			strategy: ['custom-choice', 'custom-browser', 'baseLocale']
		}),
		tailwindcss(),
		sveltekit({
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
			// svelte-sonner ships its toast styles inside its components. The toaster is a
			// deferred unit (ui/sonner), but SvelteKit still lists a dynamic import's
			// stylesheet among a route's preloads, which put 14 KB (2.6 KB Brotli) in every
			// route's initial graph. Injected at runtime the styles ride with the toaster
			// instead; the `style-src 'unsafe-inline'` below already covers a runtime <style>.
			dynamicCompileOptions: ({ filename }) =>
				filename.includes('/node_modules/svelte-sonner/') ? { css: 'injected' } : undefined,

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
		}),
		devtoolsJson()
	],
	build: {
		// MapLibre is one ~1 MB chunk, loaded only when a map activates. Vite's
		// 500 kB warning would flag it on every build; the bundle gate
		// (scripts/bundle-budget.mjs) is the control that matters.
		chunkSizeWarningLimit: 1100
	},
	server: {
		// GHSCI gets its own fixed dev port so it never collides with another
		// project's dev server (which defaults to Vite's 5173). `strictPort` makes
		// a conflict fail loudly instead of silently drifting to the next free
		// port — drifting is what left the browser pointed at a different app's
		// 5173 while GHSCI was actually serving on 5174.
		port: 5180,
		strictPort: true,
		proxy: {
			'/api': {
				target: apiProxyTarget,
				changeOrigin: true,
				rewrite: (path) => path.replace(/^\/api/, '/api')
			}
		}
	},
	optimizeDeps: {
		// `svelte-maplibre-gl/vite` sets MapLibre's worker URL through a
		// `?worker&url` import, which only Vite's own pipeline understands; the
		// dependency pre-bundler cannot read it. MapLibre itself stays out too: a
		// deep import of an optimized package resolves into the optimizer's output
		// directory, where the worker file does not exist, so a cold cache loaded
		// a worker URL that 404s.
		exclude: ['svelte-maplibre-gl/vite', 'maplibre-gl'],
		include: [
			'@internationalized/date',
			'@codemirror/state',
			'@codemirror/view',
			'@codemirror/lang-yaml',
			'@codemirror/theme-one-dark',
			'@codemirror/language',
			'@codemirror/autocomplete',
			'@codemirror/commands',
			// The YAML editor's checker sits behind its dynamic import, out of the
			// startup scan: the first test to open the Config page would reload mid-run.
			'@codemirror/lint',
			'@cfworker/json-schema',
			'js-yaml',
			// The d3 runtime family used by the choropleth classification + palette
			// registry. Pre-bundling them keeps Vitest from re-optimizing mid-run (which
			// reloads a test → flaky/duplicated runs).
			'd3-array',
			'd3-scale-chromatic',
			// Loaded through a dynamic import when the region draw tool is first
			// used. Without pre-bundling, vitest browser mode re-optimizes mid-run
			// the first time a test reaches that import, which reloads the test file.
			'terra-draw',
			// Every map sits behind a dynamic import (the deferred map units), so the
			// optimizer's startup scan never sees it: the first test to mount a map
			// would discover it and reload mid-run.
			'svelte-maplibre-gl',
			'terra-draw-maplibre-gl-adapter'
		]
	},
	resolve: {
		dedupe: ['@codemirror/state', '@codemirror/view']
	},
	test: {
		expect: { requireAssertions: true },
		projects: [
			{
				test: {
					name: 'client',
					browser: {
						enabled: true,
						provider: {
							...playwrightProvider,
							providerFactory: (project) =>
								new PlaywrightProvider(project, playwrightProvider.options)
						},
						instances: [{ browser: 'chromium', headless: true }],
						// Vitest 5 made string locators match exactly. The suite was written
						// for substring matching, and an exact match quietly weakens every
						// absence assertion: `getByText('Retry')` + `.not.toBeInTheDocument()`
						// would no longer catch "Retry now". Opt in per call with
						// `{ exact: true }`, or use a RegExp.
						locators: { exact: false }
					},
					include: ['src/**/*.svelte.{test,spec}.{js,ts}'],
					// Vitest's browser default is 15 s, and a click may only spend what is
					// left of it. Interactive tests that take under a second here take 5-13 s
					// on the CI box, shared with the other runners and production. The two
					// longest ran out at 15 s and failed main three pushes running, one of
					// them on its last click, with nothing wrong.
					testTimeout: 30_000,
					// The browser server's port. Vitest gives every browser project the same
					// fixed default (63315) and refuses a second suite on the host, so CI —
					// several runners on one box — passes each run a free one rather than
					// queueing every browser suite behind a host-wide lock. Unset locally.
					...(process.env.GHSCI_VITEST_PORT
						? { api: { port: Number(process.env.GHSCI_VITEST_PORT), strictPort: true } }
						: {}),
					// Runs before each test file is imported — which is when the
					// project store's singleton is constructed. See the file.
					setupFiles: ['./vitest-setup-client.ts', './vitest-setup-console.ts']
				}
			},
			{
				test: {
					name: 'server',
					environment: 'node',
					setupFiles: ['./vitest-setup-console.ts'],
					include: ['src/**/*.{test,spec}.{js,ts}'],
					exclude: ['src/**/*.svelte.{test,spec}.{js,ts}']
				}
			}
		]
	}
});
