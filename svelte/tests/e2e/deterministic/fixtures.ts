import AxeBuilder from '@axe-core/playwright';
import { test as base, expect, type Page } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';

type BrowserMetrics = {
	navigation: { domContentLoadedMs: number; loadMs: number } | null;
	longTasks: { startTime: number; duration: number }[];
	layoutShift: number;
	largestContentfulPaintMs: number;
	resourceCount: number;
	transferBytes: number;
	domNodes: number;
	jsHeapUsedBytes: number | null;
};

export const test = base.extend<{ releaseEvidence: void }>({
	releaseEvidence: [
		async ({ page }, use, testInfo) => {
			await page.addInitScript(() => {
				type Entry = {
					startTime: number;
					duration: number;
					value?: number;
					hadRecentInput?: boolean;
				};
				const state = { longTasks: [] as Entry[], layoutShift: 0, largestContentfulPaintMs: 0 };
				(window as unknown as { __ghsciPerformance: typeof state }).__ghsciPerformance = state;
				const cspViolations: string[] = [];
				(window as unknown as { __ghsciCspViolations: string[] }).__ghsciCspViolations =
					cspViolations;
				document.addEventListener('securitypolicyviolation', (event) => {
					cspViolations.push(
						`${event.violatedDirective} blocked ${event.blockedURI || event.sourceFile || '(inline)'}`
					);
				});
				try {
					new PerformanceObserver((list) => {
						state.longTasks.push(
							...(list.getEntries() as Entry[]).map(({ startTime, duration }) => ({
								startTime,
								duration
							}))
						);
					}).observe({ type: 'longtask', buffered: true });
					new PerformanceObserver((list) => {
						for (const entry of list.getEntries() as Entry[]) {
							if (!entry.hadRecentInput) state.layoutShift += entry.value ?? 0;
						}
					}).observe({ type: 'layout-shift', buffered: true });
					new PerformanceObserver((list) => {
						state.largestContentfulPaintMs = list.getEntries().at(-1)?.startTime ?? 0;
					}).observe({ type: 'largest-contentful-paint', buffered: true });
				} catch {
					// Chromium normally supports all observers; unsupported metrics remain zero.
				}
			});

			await use();

			if (!page.url().startsWith('http')) return;
			const accessibility = await new AxeBuilder({ page })
				.withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
				.analyze();
			// Every rule in this run is tagged WCAG A/AA. Impact ranks remediation
			// priority; it does not make a conformance failure optional.
			const blocking = accessibility.violations;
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
				const state = (
					window as unknown as {
						__ghsciPerformance: Pick<
							BrowserMetrics,
							'longTasks' | 'layoutShift' | 'largestContentfulPaintMs'
						>;
					}
				).__ghsciPerformance;
				const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
				const memory = performance as Performance & { memory?: { usedJSHeapSize: number } };
				return {
					navigation: navigation
						? {
								domContentLoadedMs: navigation.domContentLoadedEventEnd,
								loadMs: navigation.loadEventEnd
							}
						: null,
					longTasks: state.longTasks,
					layoutShift: state.layoutShift,
					largestContentfulPaintMs: state.largestContentfulPaintMs,
					resourceCount: resources.length,
					transferBytes: resources.reduce((total, resource) => total + resource.transferSize, 0),
					domNodes: document.querySelectorAll('*').length,
					jsHeapUsedBytes: memory.memory?.usedJSHeapSize ?? null
				};
			});
			const performancePath = testInfo.outputPath('browser-performance.json');
			await writeFile(performancePath, JSON.stringify(metrics, null, 2));
			await testInfo.attach('browser-performance.json', {
				path: performancePath,
				contentType: 'application/json'
			});

			expect(blocking, 'WCAG 2 A/AA violations').toEqual([]);
			expect(cspViolations, 'Content-Security-Policy violations').toEqual([]);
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
	const result = await new AxeBuilder({ page })
		.withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
		.analyze();
	expect(result.violations, `WCAG 2 A/AA violations (${state})`).toEqual([]);
}
