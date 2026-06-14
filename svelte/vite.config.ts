import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { playwright } from '@vitest/browser-playwright';
import devtoolsJson from 'vite-plugin-devtools-json';
import { defineConfig } from 'vitest/config';

export default defineConfig({
	plugins: [tailwindcss(), sveltekit(), devtoolsJson()],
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
				target: 'http://localhost:8000',
				changeOrigin: true,
				rewrite: (path) => path.replace(/^\/api/, '/api')
			}
		}
	},
	optimizeDeps: {
		include: [
			'@codemirror/state',
			'@codemirror/view',
			'@codemirror/lang-yaml',
			'@codemirror/theme-one-dark',
			'@codemirror/language',
			'@codemirror/autocomplete',
			'@codemirror/commands'
		]
	},
	resolve: {
		dedupe: ['@codemirror/state', '@codemirror/view']
	},
	ssr: {
		// @tanstack/svelte-query ships .svelte components; Vite must compile them
		// during SSR rather than leave the package external for Node to load raw
		// (which throws "Unknown file extension .svelte").
		noExternal: ['@tanstack/svelte-query']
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
					exclude: ['src/lib/server/**']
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
