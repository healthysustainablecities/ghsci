import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { page } from 'vitest/browser';
import { expect, test, vi } from 'vitest';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/preferences/language') } }));

import SectionShell from './SectionShell.svelte';

test('the current section has the light tint, not the primary block', async () => {
	await page.viewport(1280, 800);
	const screen = await render(SectionShell, {
		title: 'Preferences',
		back: { href: '/', label: 'Projects' },
		sections: [{ href: '/preferences/language', label: 'Language', status: 'Missing' }],
		listLabel: 'Sections',
		children: createRawSnippet(() => ({ render: () => '<div></div>' }))
	});
	const item = screen.getByRole('link', { name: /Language/ });
	await expect.element(item).toHaveClass('bg-accent', 'text-accent-foreground');
	await expect.element(item).not.toHaveClass('bg-primary');
	// The badge must stay readable on the tint.
	await expect.element(screen.getByText('Missing')).toHaveClass('text-accent-foreground/80');
});
