import { defineConfig, devices } from '@playwright/test';

const e2ePort = Number(process.env.GHSCI_E2E_PORT ?? '5180');
const live = process.env.GHSCI_E2E_MODE === 'live';
const localOrigin = `http://localhost:${e2ePort}`;
const e2eOrigin = live ? (process.env.GHSCI_E2E_BASE_URL ?? localOrigin) : localOrigin;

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
// Default mode uses frozen HTTP-boundary fixtures and starts Vite itself. Live
// mode (`npm run test:e2e:live`) reads a published project from a real API. The
// no-skips reporter makes missing evidence fail in both modes.
export default defineConfig({
	testDir: 'tests/e2e',
	preserveOutput: 'always',
	// Live maps may wait on real basemap tiles. Deterministic tests replace the
	// remote style with an empty local style and normally finish much sooner.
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
	reporter: [
		...(process.env.CI ? ([['github']] as const) : []),
		['list'],
		['./tests/e2e/no-skips-reporter.ts']
	],
	use: {
		baseURL: e2eOrigin,
		trace: 'on-first-retry',
		screenshot: 'only-on-failure'
	},
	projects: live
		? [
				// The deployment tier signs in once and exercises real, published data.
				{ name: 'setup', testMatch: /auth\.setup\.ts/ },
				{
					name: 'live-chromium',
					testIgnore: [/auth\.setup\.ts/, /deterministic\//],
					use: {
						...devices['Desktop Chrome'],
						storageState: 'test-results/.auth/state.json'
					},
					dependencies: ['setup']
				}
			]
		: [
				{
					name: 'deterministic-chromium',
					testMatch: /deterministic\/.*\.spec\.ts/,
					use: { ...devices['Desktop Chrome'] }
				}
			],
	// A remote target (GHSCI_E2E_BASE_URL) must NEVER fall back to launching a
	// local vite: if the deployment is down, that is the finding — not a reason
	// to silently test a dev server instead. The webServer exists only for the
	// localhost default.
	webServer:
		live && process.env.GHSCI_E2E_BASE_URL
			? undefined
			: {
					command: `npm run dev -- --port ${e2ePort} --strictPort`,
					url: e2eOrigin,
					// A dev server is usually already up while working; don't fight it.
					reuseExistingServer: true,
					timeout: 120_000
				}
});
