import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import SettingsBreadcrumb from './SettingsBreadcrumb.svelte';

test('the way out of settings is a link, at the top, to the project overview', async () => {
	const screen = await render(SettingsBreadcrumb, { projectId: 'p1', sectionLabel: 'Region' });

	await expect
		.element(screen.getByTestId('settings-breadcrumb-back'))
		.toHaveAttribute('href', '/projects/p1');
});

test('the current section is the last crumb, marked, and not a link', async () => {
	// A link to where you already stand is a dead control, and a screen reader
	// needs `aria-current` to know which crumb is the page.
	const screen = await render(SettingsBreadcrumb, { projectId: 'p1', sectionLabel: 'Indicators' });

	const current = await screen.getByText('Indicators').element();
	expect(current.getAttribute('aria-current')).toBe('page');
	expect(current.closest('a')).toBeNull();
});

test('a settings route with no matching section still gets a trail out', async () => {
	const screen = await render(SettingsBreadcrumb, { projectId: 'p1' });

	await expect
		.element(screen.getByTestId('settings-breadcrumb-back'))
		.toHaveAttribute('href', '/projects/p1');
	expect(document.querySelectorAll('[aria-current="page"]').length).toBe(0);
});
