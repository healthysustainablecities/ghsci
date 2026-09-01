import { defineConfig, devices } from '@playwright/test';

const e2ePort = Number(process.env.GHSCI_E2E_PORT ?? '5180');
const e2eOrigin = process.env.GHSCI_E2E_BASE_URL ?? `http://localhost:${e2ePort}`;

// Tier 3 of the frontend testing model in `docs/architecture/18_FRONTEND_ARCHITECTURE.md`
// — the one that was documented but never existed.
//
// It earns its keep on exactly the class of defect the Vitest tiers CANNOT see,
// because they stub the map and never produce real CSS:
//   * Tailwind emitting nothing for `routes/projects/[project_id]/**` (v4 reads the
//     brackets as glob syntax), which sized the rail by its content and left the
//     map ZERO pixels wide — while svelte-check, eslint and `npm run build` were
//     all green.
//   * MapLibre id collisions between a result surface and an input layer of the
//     same slug, which silently dropped one of the two.
//   * CSP violations from a dependency fetching a stylesheet off a CDN.
//   * A route load firing a mutation (the auto-apply this work removed).
//
// Vite is started here; the API is NOT. These tests read a project that has
// already been analysed, so they check against real data instead of a fixture
// that could drift from it — see `tests/e2e/fixtures.ts`, which skips the suite
// with a clear reason when the API or a built project is absent.
export default defineConfig({
	testDir: 'tests/e2e',
	// The map waits on real basemap tiles over the network.
	timeout: 60_000,
	expect: { timeout: 15_000 },
	// Serial, deliberately: every test here mounts a MapLibre map, and parallel
	// workers exhaust headless Chromium's WebGL context limit — the canvas then
	// never mounts and the failure looks like a selector bug rather than
	// contention. A handful of map tests are not worth the flake.
	fullyParallel: false,
	workers: 1,
	forbidOnly: !!process.env.CI,
	retries: process.env.CI ? 1 : 0,
	reporter: process.env.CI ? [['github'], ['list']] : [['list']],
	use: {
		baseURL: e2eOrigin,
		trace: 'on-first-retry',
		screenshot: 'only-on-failure'
	},
	projects: [
		// Signs in once (or writes an empty state when auth is off) so every
		// spec runs with the same session; see tests/e2e/auth.setup.ts.
		{ name: 'setup', testMatch: /auth\.setup\.ts/ },
		{
			name: 'chromium',
			use: {
				...devices['Desktop Chrome'],
				storageState: 'test-results/.auth/state.json'
			},
			dependencies: ['setup']
		}
	],
	// A remote target (GHSCI_E2E_BASE_URL) must NEVER fall back to launching a
	// local vite: if the deployment is down, that is the finding — not a reason
	// to silently test a dev server instead. The webServer exists only for the
	// localhost default.
	webServer: process.env.GHSCI_E2E_BASE_URL
		? undefined
		: {
				command: `npm run dev -- --port ${e2ePort} --strictPort`,
				url: e2eOrigin,
				// A dev server is usually already up while working; don't fight it.
				reuseExistingServer: true,
				timeout: 120_000
			}
});
