import { defineConfig, devices } from '@playwright/test';

const live = process.env.GHSCI_E2E_MODE === 'live';
// The timing qualification (tests/e2e/qualification): the deterministic fixtures on
// a generated grid, judged over trials. Never retried here: the release gate
// re-runs the whole qualification once instead.
const qualification = process.env.GHSCI_E2E_MODE === 'qualification';
// The deterministic tier runs on the production build, on its own port, so a dev
// server left running on 5180 is never mistaken for the build under test.
const e2ePort = Number(process.env.GHSCI_E2E_PORT ?? (live ? '5180' : '4173'));
const localOrigin = live ? `http://localhost:${e2ePort}` : `http://127.0.0.1:${e2ePort}`;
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
// Default mode uses frozen HTTP-boundary fixtures and serves the production build. Live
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
	// One retry, so a failure leaves a trace. A test that then passes still fails
	// the run: a flaky journey is a finding.
	retries: process.env.CI && !qualification ? 1 : 0,
	// Something every journey needs is broken: stop, rather than run into the job's
	// time limit, which cancels the job and uploads no traces.
	maxFailures: process.env.CI && !qualification ? 10 : 0,
	failOnFlakyTests: !!process.env.CI && !qualification,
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
					// Anchored at tests/e2e: the patterns match ABSOLUTE paths, so a bare
					// directory name would also match a checkout named after it.
					testIgnore: [
						/auth\.setup\.ts/,
						/tests\/e2e\/deterministic\//,
						/tests\/e2e\/qualification\//
					],
					use: {
						...devices['Desktop Chrome'],
						storageState: 'test-results/.auth/state.json'
					},
					dependencies: ['setup']
				}
			]
		: qualification
			? [
					{
						name: 'qualification-chromium',
						testDir: 'tests/e2e/qualification',
						use: { ...devices['Desktop Chrome'] }
					}
				]
			: [
					{
						name: 'deterministic-chromium',
						testDir: 'tests/e2e/deterministic',
						use: { ...devices['Desktop Chrome'] }
					}
				],
	// A remote target (GHSCI_E2E_BASE_URL) must NEVER fall back to launching a
	// local server: if the deployment is down, that is the finding — not a reason
	// to silently test something else. Live mode against localhost needs the dev
	// server's API proxy; the deterministic tier mocks the API and serves the
	// production build exactly as nginx would.
	webServer:
		live && process.env.GHSCI_E2E_BASE_URL
			? undefined
			: {
					command: live
						? `npm run dev -- --port ${e2ePort} --strictPort`
						: `npm run build && node scripts/serve-build.mjs ${e2ePort}`,
					url: e2eOrigin,
					reuseExistingServer: !process.env.CI,
					timeout: 180_000
				}
});
