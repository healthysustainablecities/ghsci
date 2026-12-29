import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// A run is said once: by the top bar's pill, on every page. No page says its
// phase again, and the pill's words are never cut. Measured with the real CSS.

const es = JSON.parse(
	readFileSync(new URL('../../../messages/es.json', import.meta.url), 'utf8')
) as Record<string, string>;

const PROJECT = `/projects/${FIXTURE_PROJECT_ID}`;

function phase(key: string, status: string, position: number, tasks: object[] = []) {
	return {
		id: `phase-${key}`,
		phase_key: key,
		position,
		status,
		steps_total: 70,
		steps_done: status === 'succeeded' ? 70 : status === 'running' ? 36 : 0,
		warning_count: 0,
		error: null,
		in_run: true,
		freshness: status === 'succeeded' ? 'current' : 'stale',
		tasks
	};
}

async function running(page: Page, phases: ReturnType<typeof phase>[]) {
	const state = {
		workflow_run_id: 'run-once',
		status: 'running',
		scope: 'through_descendants',
		target_phase: 'report_generation',
		error: null,
		waiting_reason: null,
		phases
	};
	await page.route('**/api/v1/projects/*/workflow-state', (route) =>
		route.fulfill({ json: state })
	);
	await page.route('**/api/v1/workflow-runs/*', (route) => route.fulfill({ json: state }));
}

/** The elements outside the run panel whose own text holds `words`. Live regions
 *  speak to screen readers only, and are not on the page. */
const saying = (page: Page, words: string) =>
	page.evaluate(
		(words) =>
			[...document.querySelectorAll('body *')]
				.filter(
					(el) =>
						!el.closest('[role=status], [aria-live], [data-testid=run-panel], script') &&
						el.checkVisibility() &&
						[...el.childNodes].some(
							(node) => node.nodeType === Node.TEXT_NODE && node.textContent?.includes(words)
						)
				)
				.map((el) => `${el.tagName} ${el.closest('#run-details') ? 'pill' : el.textContent}`),
		words
	);

/** What the top bar cuts or pushes out: text wider than its box in the pill, and
 *  any control past the window's edge or over the one beside it. */
const broken = (page: Page) =>
	page.evaluate(() => {
		const out: string[] = [];
		const pill = document.querySelector('#run-details')!.parentElement!;
		for (const el of [pill, ...pill.querySelectorAll('*')]) {
			// 1 px: for screen readers only.
			if (el.clientWidth > 1 && el.scrollWidth > el.clientWidth)
				out.push(`cut: ${el.textContent?.trim()} ${el.scrollWidth} > ${el.clientWidth}`);
		}
		const utilities = document.querySelector('[data-testid=utility-actions]')!;
		for (const el of utilities.querySelectorAll('a, button')) {
			const { right } = el.getBoundingClientRect();
			if (right > innerWidth)
				out.push(`outside: ${el.getAttribute('aria-label')} ${right} > ${innerWidth}`);
		}
		const end = pill.getBoundingClientRect().right;
		const start = utilities.getBoundingClientRect().left;
		if (end > start) out.push(`overlap: pill ends at ${end}, utilities start at ${start}`);
		return out;
	});

const PAGES = ['', '/analysis', '/settings/project', '/preferences/appearance'];

for (const width of [1280, 800, 375])
	test(`a run is said once, whole, on every page (${width} px)`, async ({ page }) => {
		await page.setViewportSize({ width, height: 844 });
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.indicator_computation_running);
		await running(page, [
			phase('data_preparation', 'succeeded', 100),
			phase('indicator_computation', 'running', 200),
			phase('report_generation', 'blocked', 300)
		]);
		for (const path of PAGES) {
			// Preferences has no project in its address: the one last open is resumed.
			await page.goto(path.startsWith('/preferences') ? path : PROJECT + path);
			await expect(page.locator('#run-details')).toHaveAccessibleName(/^Computing indicators/);
			await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
			expect(await saying(page, 'Computing indicators'), path).toEqual(['SPAN pill']);
			expect(await broken(page), path).toEqual([]);
		}
	});

// The longest words the pill has: a failed download while preparation goes on, in
// Spanish, beside a long project name.
for (const width of [640, 800, 1024])
	for (const language of ['en', 'es'])
		test(`a long status and project name fit the top bar (${width} px, ${language})`, async ({
			page
		}) => {
			await page.setViewportSize({ width, height: 844 });
			await installArtifactFixture(page, ARTIFACT_SCENARIOS.preparation_running);
			await page.addInitScript(
				(language) => localStorage.setItem('ghsci_ui_language', language),
				language
			);
			const name = 'Metropolitan City of Santa Cruz de Tenerife and La Laguna';
			await page.route('**/api/v1/projects/*/draft', (route) =>
				route.fulfill({
					json: { name, codename: 'long', country: { code: 'ES' }, region: { kind: 'place' } }
				})
			);
			await running(page, [
				phase('data_preparation', 'running', 100, [
					{
						task_key: 'gtfs.download',
						node_ref: 'gtfs.gtfs.download',
						task_kind: 'loader_step',
						status: 'failed',
						required: true,
						current_attempt_number: 1
					}
				]),
				phase('indicator_computation', 'blocked', 200),
				phase('report_generation', 'blocked', 300)
			]);
			await page.goto(`${PROJECT}/analysis`);
			const headline =
				language === 'es'
					? es.run_download_failed.replace('{source}', es.source_gtfs)
					: 'Download failed — Transit timetable';
			await expect(page.locator('#run-details')).toContainText(headline);
			expect(await broken(page)).toEqual([]);
		});
