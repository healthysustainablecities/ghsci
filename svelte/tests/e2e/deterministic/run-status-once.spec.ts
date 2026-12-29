import { readFileSync } from 'node:fs';
import type { Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture
} from './artifact-fixtures';
import { expect, test } from './fixtures';

// A run is said once: by the top bar's pill, on every page. No page says its
// phase again, and the pill's ordinary words are whole: only a very long status
// ends in an ellipsis. Measured with the real CSS.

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

async function running(
	page: Page,
	phases: ReturnType<typeof phase>[],
	waiting_reason: string | null = null
) {
	const state = {
		workflow_run_id: 'run-once',
		status: 'running',
		scope: 'through_descendants',
		target_phase: 'report_generation',
		error: null,
		waiting_reason,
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

/** Controls past the window's edge, or under the one beside them. */
const pushedOut = (page: Page) =>
	page.evaluate(() => {
		const out: string[] = [];
		const utilities = document.querySelector('[data-testid=utility-actions]')!;
		for (const el of utilities.querySelectorAll('a, button')) {
			const { left, right, width } = el.getBoundingClientRect();
			if (left < 0 || right > innerWidth || width < 20)
				out.push(`${el.getAttribute('aria-label')}: ${left} to ${right} of ${innerWidth}`);
		}
		const end = document
			.querySelector('#run-details')!
			.parentElement!.getBoundingClientRect().right;
		const start = utilities.getBoundingClientRect().left;
		if (end > start) out.push(`overlap: pill ends at ${end}, utilities start at ${start}`);
		return out;
	});

/** Text wider than its box in the pill. */
const cut = (page: Page) =>
	page.evaluate(() => {
		const pill = document.querySelector('#run-details')!.parentElement!;
		return (
			[pill, ...pill.querySelectorAll('*')]
				// 1 px: for screen readers only.
				.filter((el) => el.clientWidth > 1 && el.scrollWidth > el.clientWidth)
				.map((el) => `${el.textContent?.trim()} ${el.scrollWidth} > ${el.clientWidth}`)
		);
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
			expect(await cut(page), path).toEqual([]);
			expect(await pushedOut(page), path).toEqual([]);
		}
	});

test('on a phone a run waiting for a slot says so in words', async ({ page }) => {
	await page.setViewportSize({ width: 375, height: 844 });
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.indicator_computation_running);
	await running(
		page,
		[
			phase('data_preparation', 'pending', 100),
			phase('indicator_computation', 'blocked', 200),
			phase('report_generation', 'blocked', 300)
		],
		'waiting_for_capacity'
	);
	await page.goto(PROJECT);
	const words = page.locator('#run-details').getByTitle('Waiting for a free slot');
	// More than the 1 px of words for screen readers only.
	await expect.poll(async () => (await words.boundingBox())?.width ?? 0).toBeGreaterThan(20);
	expect(await pushedOut(page)).toEqual([]);
});

test('on the Overview at 800 px a run is cancelled in two taps', async ({ page }) => {
	await page.setViewportSize({ width: 800, height: 844 });
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.indicator_computation_running);
	await running(page, [
		phase('data_preparation', 'succeeded', 100),
		phase('indicator_computation', 'running', 200),
		phase('report_generation', 'blocked', 300)
	]);
	const sent: string[] = [];
	await page.route('**/api/v1/workflow-runs/*/cancel', (route) => {
		sent.push(new URL(route.request().url()).pathname);
		return route.fulfill({ status: 202, json: {} });
	});
	await page.goto(PROJECT);
	await page.locator('#run-details').click();
	await page.getByTestId('run-panel').getByRole('button', { name: 'Cancel run' }).click();
	await expect.poll(() => sent).toEqual(['/api/v1/workflow-runs/run-once/cancel']);
});

/** A run in `language`, beside a long project name, on the Analysis page. */
async function longName(
	page: Page,
	language: string,
	phases: ReturnType<typeof phase>[],
	routes?: () => Promise<unknown>
) {
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.preparation_running);
	await routes?.();
	await page.addInitScript(
		(language) => localStorage.setItem('ghsci_ui_language', language),
		language
	);
	const name = 'Metropolitan City of Santa Cruz de Tenerife and La Laguna';
	const project = { project_id: FIXTURE_PROJECT_ID, codename: 'long', name };
	await page.route('**/api/v1/projects', (route) => route.fulfill({ json: [project] }));
	await page.route('**/api/v1/projects/*/draft', (route) =>
		route.fulfill({
			json: { name, codename: 'long', country: { code: 'ES' }, region: { kind: 'place' } }
		})
	);
	await running(page, phases);
	await page.goto(`${PROJECT}/analysis`);
}

const WIDTHS = [640, 800, 1024, 1280];
const TEXTS = {
	en: {
		preparing: 'Preparing data',
		reporting: 'Generating report',
		failed: 'Download failed — Transit timetable'
	},
	es: {
		preparing: es.phase_prepare_active,
		reporting: es.phase_report_active,
		failed: es.run_download_failed.replace('{source}', es.source_gtfs)
	}
};

for (const width of WIDTHS)
	for (const language of ['en', 'es'] as const) {
		for (const kind of ['preparing', 'reporting'] as const)
			test(`a phase's words are whole (${kind}, ${width} px, ${language})`, async ({ page }) => {
				await page.setViewportSize({ width, height: 844 });
				const data = kind === 'preparing' ? 'running' : 'succeeded';
				await longName(page, language, [
					phase('data_preparation', data, 100),
					phase('indicator_computation', kind === 'preparing' ? 'blocked' : 'succeeded', 200),
					phase('report_generation', kind === 'preparing' ? 'blocked' : 'running', 300)
				]);
				await expect(page.locator('#run-details')).toContainText(TEXTS[language][kind]);
				expect(await cut(page)).toEqual([]);
				expect(await pushedOut(page)).toEqual([]);
			});

		// The longest words the pill has: a failed download while preparation goes on.
		test(`a long status keeps the buttons on screen (${width} px, ${language})`, async ({
			page
		}) => {
			await page.setViewportSize({ width, height: 844 });
			await longName(page, language, [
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
			// Whole or ending in an ellipsis, the words are all in the title.
			const headline = TEXTS[language].failed;
			await expect(page.locator('#run-details').getByTitle(headline)).toHaveText(headline);
			expect(await pushedOut(page)).toEqual([]);
		});
	}

// Signed in, the account menu is one more button for the pill to keep clear of.
for (const width of [640, 1024])
	test(`signed in, an ordinary phase is whole (${width} px, es)`, async ({ page }) => {
		await page.setViewportSize({ width, height: 844 });
		await longName(
			page,
			'es',
			[
				phase('data_preparation', 'succeeded', 100),
				phase('indicator_computation', 'running', 200),
				phase('report_generation', 'blocked', 300)
			],
			() =>
				page.route('**/api/v1/auth/me', (route) =>
					route.fulfill({
						json: {
							id: 'u1',
							email: 'someone@example.org',
							display_name: null,
							role: 'member',
							mfa_required: false,
							ui_language: 'es'
						}
					})
				)
		);
		await expect(
			page.getByTestId('utility-actions').getByRole('button', { name: es.account_label })
		).toBeVisible();
		await expect(page.locator('#run-details')).toContainText(es.phase_compute_active);
		expect(await cut(page)).toEqual([]);
		expect(await pushedOut(page)).toEqual([]);
	});
