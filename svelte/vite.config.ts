import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { paraglideVitePlugin } from '@inlang/paraglide-js';
import { playwright } from '@vitest/browser-playwright';
import devtoolsJson from 'vite-plugin-devtools-json';
import { defineConfig } from 'vitest/config';

// 127.0.0.1, NOT localhost: `make dev` starts uvicorn on --host 127.0.0.1, and Node
// resolves `localhost` to ::1 first. Any unrelated process on [::1]:8000 — a container
// publishing the port is the common one — then wins the proxy, and the dev UI silently
// reads THAT server's database while your own API answers on IPv4, unused.
const apiProxyTarget = process.env.GHSCI_API_PROXY_TARGET ?? 'http://127.0.0.1:8000';

export default defineConfig({
	plugins: [
		// i18n: compile inlang messages → $lib/paraglide on dev/build. Locale is
		// resolved client-side (localStorage → cookie → baseLocale) — no URL
		// strategy and no server reroute hook, which a client-only SPA (ssr=false)
		// could not run anyway. Add a 2nd locale by dropping messages/<locale>.json
		// and listing it in project.inlang/settings.json.
		paraglideVitePlugin({
			project: './project.inlang',
			outdir: './src/lib/paraglide',
			strategy: ['localStorage', 'cookie', 'baseLocale']
		}),
		tailwindcss(),
		sveltekit(),
		devtoolsJson()
	],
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
		// Sets MapLibre's worker URL through a `?worker&url` import, which only
		// Vite's own pipeline understands; the dependency pre-bundler cannot read it.
		exclude: ['svelte-maplibre-gl/vite'],
		include: [
			'@internationalized/date',
			'@codemirror/state',
			'@codemirror/view',
			'@codemirror/lang-yaml',
			'@codemirror/theme-one-dark',
			'@codemirror/language',
			'@codemirror/autocomplete',
			'@codemirror/commands',
			// The d3 runtime family used by the choropleth classification + palette
			// registry. Pre-bundling them keeps Vitest from re-optimizing mid-run (which
			// reloads a test → flaky/duplicated runs).
			'd3-array',
			'd3-scale-chromatic',
			// Loaded through a dynamic import when the region draw tool is first
			// used. Without pre-bundling, vitest browser mode re-optimizes mid-run
			// the first time a test reaches that import, which reloads the test file.
			'terra-draw',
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
				extends: './vite.config.ts',
				test: {
					name: 'client',
					browser: {
						enabled: true,
						provider: playwright(),
						instances: [{ browser: 'chromium', headless: true }]
					},
					include: ['src/**/*.svelte.{test,spec}.{js,ts}'],
					// Runs before each test file is imported — which is when the
					// project store's singleton is constructed. See the file.
					setupFiles: ['./vitest-setup-client.ts']
				}
			},
			{
				extends: './vite.config.ts',
				test: {
					name: 'server',
					environment: 'node',
					include: ['src/**/*.{test,spec}.{js,ts}'],
					exclude: ['src/**/*.svelte.{test,spec}.{js,ts}']
				}
			}
		]
	}
});
