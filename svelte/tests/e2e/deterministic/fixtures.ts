import AxeBuilder from '@axe-core/playwright';
import { test as base, expect, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { fixtureIdOf, unhandledEndpointsOf } from './artifact-fixtures';

// Every axe rule tagged WCAG 2.0, 2.1 or 2.2 at level A or AA. One list, so the
// end-of-test audit and the mid-journey one cannot drift apart.
const WCAG_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

// Landmark and heading rules outside the WCAG tag sets above: one <main>, one
// <h1>, and no skipped heading levels, on every page a journey visits.
const STRUCTURE_RULES = [
	'landmark-no-duplicate-main',
	'landmark-one-main',
	'page-has-heading-one',
	'heading-order',
	'landmark-unique'
];

/** An axe audit of the page as it rests. axe reads colours as rendered, so text
 *  mid-fade reports the contrast of one frame: a toast fading in measured 2.79:1 on
 *  a slow runner, and passed on the retry. Every running, finite animation and
 *  transition finishes first (looping spinners never do), within 5 s. */
async function audit(page: Page) {
	await page.evaluate(() =>
		Promise.race([
			Promise.all(
				document
					.getAnimations()
					.filter(
						(animation) =>
							animation.playState === 'running' &&
							animation.effect?.getComputedTiming().iterations !== Infinity
					)
					.map((animation) => animation.finished.catch(() => {}))
			),
			new Promise((settled) => setTimeout(settled, 5_000))
		])
	);
	const wcag = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
	const structure = await new AxeBuilder({ page }).withRules(STRUCTURE_RULES).analyze();
	// `page-has-heading-one` (above) only proves there is AT LEAST one <h1>; nothing
	// in axe's rule set proves there is AT MOST one, yet 18_FRONTEND_ARCHITECTURE.md
	// promises "One <h1> per view". Both of this function's call sites share this
	// check, so a second <h1> on any journey or mid-journey state fails here.
	expect(await page.locator('h1').count(), 'at most one <h1> per view').toBeLessThanOrEqual(1);
	return { ...wcag, violations: [...wcag.violations, ...structure.violations] };
}

// The browser budget (docs/architecture/26_FRONTEND_PERFORMANCE.md). LCP and INP
// are durations, so they are judged over trials by the qualification job. A
// layout shift is a defect on any machine, so every journey is held to it.
const CLS_BUDGET = 0.1;

// The IIFE build declares a `webVitals` var. Playwright runs an init script in
// a scope of its own, so the global has to be assigned explicitly.
export const WEB_VITALS =
	readFileSync(
		fileURLToPath(import.meta.resolve('web-vitals/attribution')).replace(/\.js$/, '.iife.js'),
		'utf8'
	) + '\nwindow.webVitals = webVitals;';

export const COMMIT =
	process.env.GITHUB_SHA ?? execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();

/** A web-vitals report: the latest value for one metric on one page load. */
type Vital = {
	id: string;
	name: 'CLS' | 'LCP' | 'INP';
	value: number;
	rating: string;
	url: string;
	attribution: Record<string, string | number | boolean>;
};

type BrowserMetrics = {
	navigation: { domContentLoadedMs: number; loadMs: number } | null;
	longAnimationFrames: {
		startTime: number;
		duration: number;
		blockingDuration: number;
		script: string | null;
	}[];
	resourceCount: number;
	transferBytes: number;
	domNodes: number;
	jsHeapUsedBytes: number | null;
};

/** Console errors a journey is expected to log, each with the reason. Anything
 *  else on the console is a defect the journey would otherwise hide. */
const EXPECTED_CONSOLE_ERRORS: { pattern: RegExp; reason: string }[] = [
	{
		pattern: /status of 404 .*\/api\/v1\/auth\/me\)$/,
		reason:
			'the fixture is a deployment without auth, and its server answers /auth/me with 404; the browser logs every 4xx response'
	},
	{
		pattern: /status of 404 .*\/projects\/00000000-0000-4000-8000-000000000009\//,
		reason: 'the home journey returns to a project that was deleted'
	},
	{
		pattern: /status of 40[13] .*\/layers\/open_space\/geojson\?/,
		reason:
			'the refused-layer journeys answer the open-space layer with 401 and 403; the browser logs every 4xx response'
	},
	{
		pattern: /^Map source open_space failed:/,
		reason: 'the refused-layer journey refuses the open-space layer, and the map says so'
	},
	{
		pattern: /status of 404 .*\/rasters\/[0-9a-f]{64}\.json\)$/,
		reason: 'the failed-raster journey answers a TileJSON with 404'
	},
	{
		pattern: /status of 503 .*\/rasters\/[0-9a-f]{64}\/\d+\/\d+\/\d+\.png\)$/,
		reason: 'the unavailable-value journey answers the value tiles with 503'
	}
];

export const test = base.extend<{ releaseEvidence: void }>({
	releaseEvidence: [
		async ({ page }, use, testInfo) => {
			const vitals = new Map<string, Vital>();
			await page.exposeBinding('__ghsciVital', (_source, vital: Vital) => {
				vitals.set(vital.id, vital);
			});
			const errors: string[] = [];
			page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
			page.on('console', (message) => {
				if (message.type() !== 'error') return;
				// A failed response logs only "Failed to load resource"; the URL is in
				// the location, and it is what an allow-list entry has to name.
				const text = `${message.text()} (${message.location().url})`;
				if (!EXPECTED_CONSOLE_ERRORS.some(({ pattern }) => pattern.test(text))) {
					errors.push(`console.error: ${text}`);
				}
			});

			await page.addInitScript({ content: WEB_VITALS });
			await page.addInitScript(() => {
				type Metric = {
					id: string;
					name: 'CLS' | 'LCP' | 'INP';
					value: number;
					rating: string;
					attribution: object;
				};
				const w = window as unknown as {
					webVitals: Record<
						'onCLS' | 'onLCP' | 'onINP',
						(report: (metric: Metric) => void, options: { reportAllChanges: boolean }) => void
					>;
					__ghsciVital: (vital: unknown) => void;
					__ghsciCspViolations: string[];
					__ghsciLongAnimationFrames: unknown[];
				};
				// Primitives only: the attribution objects hold DOM nodes and entries.
				const report = ({ id, name, value, rating, attribution }: Metric) =>
					w.__ghsciVital({
						id,
						name,
						value,
						rating,
						url: location.pathname,
						attribution: Object.fromEntries(
							Object.entries(attribution).filter(([, v]) => v !== null && typeof v !== 'object')
						)
					});
				for (const on of ['onCLS', 'onLCP', 'onINP'] as const) {
					w.webVitals[on](report, { reportAllChanges: true });
				}
				const frames: unknown[] = [];
				w.__ghsciLongAnimationFrames = frames;
				new PerformanceObserver((list) => {
					for (const entry of list.getEntries() as (PerformanceEntry & {
						blockingDuration: number;
						scripts: { sourceURL: string; invoker: string }[];
					})[]) {
						const script = entry.scripts[0];
						frames.push({
							startTime: entry.startTime,
							duration: entry.duration,
							blockingDuration: entry.blockingDuration,
							script: script ? `${script.invoker} ${script.sourceURL}` : null
						});
					}
				}).observe({ type: 'long-animation-frame', buffered: true });
				const cspViolations: string[] = [];
				w.__ghsciCspViolations = cspViolations;
				document.addEventListener('securitypolicyviolation', (event) => {
					cspViolations.push(
						`${event.violatedDirective} blocked ${event.blockedURI || event.sourceFile || '(inline)'}`
					);
				});
			});

			await use();

			if (!page.url().startsWith('http')) return;
			const accessibility = await audit(page);
			const cspViolations = await page.evaluate(
				() => (window as unknown as { __ghsciCspViolations?: string[] }).__ghsciCspViolations ?? []
			);
			await mkdir(testInfo.outputDir, { recursive: true });
			const accessibilityPath = testInfo.outputPath('accessibility.json');
			await writeFile(accessibilityPath, JSON.stringify(accessibility, null, 2));
			await testInfo.attach('accessibility.json', {
				path: accessibilityPath,
				contentType: 'application/json'
			});

			const metrics = await page.evaluate<BrowserMetrics>(() => {
				const navigation = performance.getEntriesByType('navigation')[0] as
					PerformanceNavigationTiming | undefined;
				const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
				const memory = performance as Performance & { memory?: { usedJSHeapSize: number } };
				return {
					navigation: navigation
						? {
								domContentLoadedMs: navigation.domContentLoadedEventEnd,
								loadMs: navigation.loadEventEnd
							}
						: null,
					longAnimationFrames: (
						window as unknown as {
							__ghsciLongAnimationFrames: BrowserMetrics['longAnimationFrames'];
						}
					).__ghsciLongAnimationFrames,
					resourceCount: resources.length,
					transferBytes: resources.reduce((total, resource) => total + resource.transferSize, 0),
					domNodes: document.querySelectorAll('*').length,
					jsHeapUsedBytes: memory.memory?.usedJSHeapSize ?? null
				};
			});
			// Hiding the page is what makes web-vitals report its final values; a
			// page with no layout shift reports CLS only then.
			await page.evaluate(() => {
				Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
				document.dispatchEvent(new Event('visibilitychange'));
			});
			await expect.poll(() => [...vitals.values()].some((v) => v.name === 'CLS')).toBe(true);

			const reported = [...vitals.values()];
			const performancePath = testInfo.outputPath('browser-performance.json');
			await writeFile(
				performancePath,
				JSON.stringify(
					{ commit: COMMIT, fixture: fixtureIdOf(page), vitals: reported, ...metrics },
					null,
					2
				)
			);
			await testInfo.attach('browser-performance.json', {
				path: performancePath,
				contentType: 'application/json'
			});

			expect(accessibility.violations, 'WCAG 2.2 A/AA and page-structure violations').toEqual([]);
			expect(cspViolations, 'Content-Security-Policy violations').toEqual([]);
			expect(errors, 'page errors and unexpected console errors').toEqual([]);
			expect(unhandledEndpointsOf(page), 'API calls the fixture does not answer').toEqual([]);
			for (const cls of reported.filter((v) => v.name === 'CLS')) {
				expect(
					cls.value,
					`CLS on ${cls.url} (${JSON.stringify(cls.attribution)})`
				).toBeLessThanOrEqual(CLS_BUDGET);
			}
		},
		{ auto: true }
	]
});

export { expect };

/** Audit the CURRENT DOM, mid-journey.
 *
 *  The fixture above audits once, after the test body, so it only ever sees the
 *  state a journey happens to end in — a combobox popup that was opened and
 *  picked from, or a disclosure panel that was closed again, is never looked at.
 *  Same rule set, so a violation found here fails for the same reason. */
export async function expectNoViolations(page: Page, state: string): Promise<void> {
	const result = await audit(page);
	expect(result.violations, `WCAG 2.2 A/AA and page-structure violations (${state})`).toEqual([]);
}
