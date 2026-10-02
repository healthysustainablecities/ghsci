import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import SettingsNextStep from './SettingsNextStep.svelte';
import type { ProjectReadiness } from '#lib/settings/readiness.js';

function readiness(over: Partial<ProjectReadiness> = {}): ProjectReadiness {
	return {
		complete: false,
		sections: [],
		missingRequired: [],
		requiredCount: 4,
		completedRequiredCount: 3,
		...over
	} as ProjectReadiness;
}

const REGION = { slug: 'region', label: 'Region', href: 'settings/region' };
const POP = { slug: 'population', label: 'Population', href: 'settings/population' };

test('it points at the first unfinished section, never at the page it sits on', async () => {
	const screen = await render(SettingsNextStep, {
		projectId: 'p1',
		readiness: readiness({ missingRequired: [REGION, POP] as never }),
		currentSlug: 'region'
	});

	await expect
		.element(screen.getByTestId('settings-next-action'))
		.toHaveAttribute('href', '/projects/p1/settings/population');
	expect(document.body.textContent).toContain('Next: Population');
});

test('when the only gap is this page it says so instead of linking nowhere', async () => {
	const screen = await render(SettingsNextStep, {
		projectId: 'p1',
		readiness: readiness({ missingRequired: [REGION] as never }),
		currentSlug: 'region'
	});

	await expect.element(screen.getByText(/finish this section/i)).toBeInTheDocument();
	expect(screen.getByTestId('settings-next-action').query()).toBeNull();
});

test('a complete setup offers the analysis, and does not command a run', async () => {
	const screen = await render(SettingsNextStep, {
		projectId: 'p1',
		readiness: readiness({ complete: true, completedRequiredCount: 4 })
	});

	await expect
		.element(screen.getByTestId('settings-next-action'))
		.toHaveAttribute('href', '/projects/p1/analysis');
	// "Go to Analysis", not "Run analysis": this link opens a page, it does not
	// start a job, and a label that reads like a command must start one.
	expect(document.body.textContent).not.toMatch(/run analysis/i);
});

test('the bar carries the forward direction only — back belongs to the breadcrumb', async () => {
	// The whole point of the split. A back link re-added here would put both
	// directions in one strip at the bottom again, which is where the only exit
	// from settings used to be buried under a page of form.
	const screen = await render(SettingsNextStep, {
		projectId: 'p1',
		readiness: readiness({ complete: true, completedRequiredCount: 4 })
	});

	await expect.element(screen.getByTestId('settings-next-step')).toBeInTheDocument();
	expect(document.body.textContent).not.toMatch(/project overview/i);
});

test('no project, no bar', async () => {
	const screen = await render(SettingsNextStep, { projectId: '', readiness: readiness() });
	expect(screen.getByTestId('settings-next-step').query()).toBeNull();
});
