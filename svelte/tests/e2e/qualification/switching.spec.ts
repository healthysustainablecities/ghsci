// The timing qualification: metric switches on a generated grid, judged over
// trials, against the browser budgets in docs/architecture/26_FRONTEND_PERFORMANCE.md.
// A deterministic journey can hold a layout shift on any machine; a duration only
// means something as a distribution, so these run here, nightly and before a
// release, and not in the per-PR journeys.
//
// GHSCI_QUALIFICATION names the case, and GHSCI_GRID_FIXTURE_DIR the grid that
// scripts/make_grid_pmtiles_fixture.py generated for it. The report is written
// whatever the verdict.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	GRID_FIXTURE,
	UNBAKED_METRIC,
	installArtifactFixture
} from '../deterministic/artifact-fixtures';
import { COMMIT, WEB_VITALS } from '../deterministic/fixtures';

const CASES = {
	/** A metro grid painted from its tiles: a switch is a paint-property change. */
	baked: ARTIFACT_SCENARIOS.current_tiles,
	/** The same grid with no metric in its archive: every metric paints from the
	 *  dynamic route, so a switch loads new tiles into the idle source and swaps. */
	dynamic: ARTIFACT_SCENARIOS.current_dynamic
};
const TRIALS = 5;
/** Unmeasured switches first: the heap grows for about twenty (MapLibre's buckets
 *  and caches warming) and then levels off, measured at 40 on the 50k grid. The
 *  budgets are about the steady state after it. */
const WARMUP = 20;
const SWITCHES = 10;
const METRICS = ['Access to fresh food', 'Access to public transport'];
/** The doc's budgets are for a user's device. The CI runner renders without a GPU
 *  on a shared server CPU, where a switch measured INP 264–296 ms and, on the
 *  feature-state join this case replaced, one ~93 ms blocking frame (2026-10-04), so
 *  it cannot judge them:
 *  it holds a bound of its own (`GHSCI_QUALIFICATION_PROFILE=runner`), set with
 *  margin over that run, which still catches a regression of that size. Abort
 *  latency and heap do not depend on the GPU and are judged the same in both. */
const PROFILES = {
	device: { inpMs: 200, longFramesP75: 0 },
	runner: { inpMs: 400, longFramesP75: 1 }
};
const PROFILE = process.env.GHSCI_QUALIFICATION_PROFILE === 'runner' ? 'runner' : 'device';
const BUDGET = { ...PROFILES[PROFILE], abortMs: 100, heapGrowth: 1.1 };
/** A switch that retains less is noise: a baked switch reloads the grid's tiles,
 *  and the caches holding them keep settling by tens of KiB well past the warm-up.
 *  A leak worth the name shows above it on every switch. */
const HEAP_NOISE_BYTES = 128 * 1024;

type Trial = {
	switches: { ms: number; longFrames: number; blockingMs: number }[];
	heapBytes: number[];
	inpMs: number;
	abortMs: number;
};

const name = process.env.GHSCI_QUALIFICATION as keyof typeof CASES;

const p75 = (values: number[]) =>
	[...values].sort((a, b) => a - b)[Math.ceil(values.length * 0.75) - 1];

/** How many times the map has gone idle: every tile loaded, the frame drawn. */
const mapIdles = (page: Page) =>
	page.locator('.maplibregl-map').getAttribute('data-idle-count').then(Number);

/** Two frames, then an idle main thread. */
const settle = (page: Page) =>
	page.evaluate(
		() =>
			new Promise<void>((done) =>
				requestAnimationFrame(() =>
					requestAnimationFrame(() => requestIdleCallback(() => done(), { timeout: 5_000 }))
				)
			)
	);

async function pickMetric(page: Page, metric: string): Promise<void> {
	await page
		.getByTestId('indicators-panel')
		.getByRole('button', { name: new RegExp(metric) })
		.click();
}

async function trial(browser: Browser): Promise<Trial> {
	const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
	const page = await context.newPage();
	await installArtifactFixture(page, CASES[name]);
	await page.addInitScript({ content: WEB_VITALS });
	await page.addInitScript(() => {
		type Frame = PerformanceEntry & { blockingDuration: number };
		const w = window as unknown as {
			webVitals: { onINP: (report: (m: { value: number }) => void, o: object) => void };
			__frames: { start: number; blockingMs: number }[];
			__inp: number;
			__aborts: { url: string; at: number }[];
			__pointerDowns: number[];
		};
		w.__frames = [];
		new PerformanceObserver((list) => {
			for (const entry of list.getEntries() as Frame[]) {
				w.__frames.push({ start: entry.startTime, blockingMs: entry.blockingDuration });
			}
		}).observe({ type: 'long-animation-frame', buffered: true });
		w.__inp = 0;
		w.webVitals.onINP((metric) => (w.__inp = Math.max(w.__inp, metric.value)), {
			reportAllChanges: true
		});
		// When a request's signal aborts, measured in the page: Playwright's own
		// click and event plumbing would add more than the budget being judged.
		w.__aborts = [];
		const realFetch = window.fetch.bind(window);
		window.fetch = (input, init) => {
			const url = input instanceof Request ? input.url : String(input);
			init?.signal?.addEventListener('abort', () =>
				w.__aborts.push({ url, at: performance.now() })
			);
			return realFetch(input, init);
		};
		w.__pointerDowns = [];
		document.addEventListener('pointerdown', () => w.__pointerDowns.push(performance.now()), {
			capture: true
		});
	});
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	const legend = page.getByTestId('results-legend');
	await expect(legend).toContainText(METRICS[0]);
	for (let index = 1; index <= WARMUP; index += 1) {
		await pickMetric(page, METRICS[index % 2]);
		await expect(legend).toContainText(METRICS[index % 2]);
	}
	await settle(page);

	const cdp = await context.newCDPSession(page);
	const heap = async () => {
		await cdp.send('HeapProfiler.collectGarbage');
		return (await cdp.send('Runtime.getHeapUsage')).usedSize;
	};
	const switches: Trial['switches'] = [];
	const heapBytes = [await heap()];
	for (let index = 1; index <= SWITCHES; index += 1) {
		const metric = METRICS[index % 2];
		const idles = await mapIdles(page);
		const start = await page.evaluate(() => performance.now());
		await pickMetric(page, metric);
		await expect(legend).toContainText(metric);
		// The window closes when the MAP has settled: a paint change re-lays out the
		// tiles in MapLibre's worker, and the main thread takes them back after the
		// legend has already changed.
		await expect.poll(() => mapIdles(page)).toBeGreaterThan(idles);
		await settle(page);
		const end = await page.evaluate(() => performance.now());
		const frames = await page.evaluate(
			([from, to]) =>
				(
					window as unknown as { __frames: { start: number; blockingMs: number }[] }
				).__frames.filter((frame) => frame.start >= from && frame.start < to),
			[start, end]
		);
		switches.push({
			ms: end - start,
			longFrames: frames.length,
			blockingMs: frames.reduce((sum, frame) => sum + frame.blockingMs, 0)
		});
		heapBytes.push(await heap());
	}

	// A metric never fetched before, held in flight, then left for another: the
	// time from that choice to the held request's abort.
	await page.route(
		(url) => url.pathname.endsWith(`/indicator-results/${UNBAKED_METRIC.resultSetId}/values`),
		() => {},
		{ times: 1 }
	);
	await pickMetric(page, UNBAKED_METRIC.name);
	await pickMetric(page, METRICS[0]);
	await expect
		.poll(() =>
			page.evaluate(
				(id) =>
					(window as unknown as { __aborts: { url: string }[] }).__aborts.some((abort) =>
						abort.url.includes(id)
					),
				UNBAKED_METRIC.resultSetId
			)
		)
		.toBe(true);
	const abortMs = await page.evaluate((id) => {
		const w = window as unknown as {
			__aborts: { url: string; at: number }[];
			__pointerDowns: number[];
		};
		const abort = w.__aborts.find((entry) => entry.url.includes(id))!;
		const choice = Math.max(...w.__pointerDowns.filter((at) => at <= abort.at));
		return abort.at - choice;
	}, UNBAKED_METRIC.resultSetId);

	// web-vitals reports INP's final value when the page is hidden.
	await page.evaluate(() => {
		Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
		document.dispatchEvent(new Event('visibilitychange'));
	});
	const inpMs = await page.evaluate(() => (window as unknown as { __inp: number }).__inp);
	await context.close();
	return { switches, heapBytes, inpMs, abortMs };
}

test(`metric switches stay within the browser budgets (${name})`, async ({ browser }, testInfo) => {
	expect(Object.keys(CASES), 'GHSCI_QUALIFICATION names a case').toContain(name);
	test.setTimeout(TRIALS * 3 * 60_000);

	const trials: Trial[] = [];
	for (let index = 0; index < TRIALS; index += 1) trials.push(await trial(browser));

	const switches = trials.flatMap((entry) => entry.switches);
	const verdict = {
		longFramesP75: p75(switches.map((entry) => entry.longFrames)),
		inpMsP75: p75(trials.map((entry) => entry.inpMs)),
		abortMsP75: p75(trials.map((entry) => entry.abortMs)),
		// The doc's budget: no trial retains more after every switch than before it.
		heapRisesEverySwitch: trials.filter((entry) =>
			entry.heapBytes
				.slice(1)
				.every((bytes, index) => bytes - entry.heapBytes[index] > HEAP_NOISE_BYTES)
		).length,
		heapGrowth: Math.max(...trials.map((entry) => entry.heapBytes.at(-1)! / entry.heapBytes[0]))
	};
	const report = {
		commit: COMMIT,
		fixture: { case: name, cells: GRID_FIXTURE.cells.length },
		runtime: `Chromium ${browser.version()}`,
		profile: `${PROFILE} budgets; Desktop Chrome viewport 1280×720, no throttling`,
		budget: BUDGET,
		verdict,
		trials
	};
	await mkdir(testInfo.outputDir, { recursive: true });
	const path = testInfo.outputPath(`qualification-${name}.json`);
	await writeFile(path, JSON.stringify(report, null, 2));
	await testInfo.attach(`qualification-${name}.json`, { path, contentType: 'application/json' });

	expect(trials, 'every trial completed').toHaveLength(TRIALS);
	expect(
		verdict.longFramesP75,
		'long animation frames in a switch window, p75'
	).toBeLessThanOrEqual(BUDGET.longFramesP75);
	expect(verdict.inpMsP75, 'INP, p75 of trials').toBeLessThanOrEqual(BUDGET.inpMs);
	expect(verdict.abortMsP75, 'obsolete request abort, p75 of trials').toBeLessThanOrEqual(
		BUDGET.abortMs
	);
	expect(verdict.heapRisesEverySwitch, 'trials whose post-GC heap rose on every switch').toBe(0);
	expect(verdict.heapGrowth, 'post-GC heap after 10 switches').toBeLessThanOrEqual(
		BUDGET.heapGrowth
	);
});
