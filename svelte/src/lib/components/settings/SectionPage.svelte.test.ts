import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import SectionPage from './SectionPage.svelte';

const children = createRawSnippet(() => ({ render: () => '<div></div>' }));

test('below the sidebar the strip already names the page, so its title is for screen readers', async () => {
	const screen = await render(SectionPage, { title: 'Reset and delete', children });
	await expect
		.element(screen.getByRole('heading', { level: 1, name: 'Reset and delete' }))
		.toHaveClass('max-lg:sr-only');
});

test('a page opened from another keeps its title: the strip names the other', async () => {
	const screen = await render(SectionPage, {
		title: 'Project file',
		back: { href: '/x', label: 'Project' },
		children
	});
	await expect
		.element(screen.getByRole('heading', { level: 1, name: 'Project file' }))
		.not.toHaveClass('max-lg:sr-only');
});
