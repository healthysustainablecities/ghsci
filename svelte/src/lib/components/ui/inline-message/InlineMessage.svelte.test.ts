import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import InlineMessage from './InlineMessage.svelte';

test('warning messages use alert semantics', async () => {
	const screen = render(InlineMessage, {
		variant: 'warning',
		title: 'Study area required',
		description: 'Define and update the study area.'
	});
	await expect.element(screen.getByRole('alert')).toHaveTextContent('Study area required');
	await expect
		.element(screen.getByRole('alert'))
		.toHaveTextContent('Define and update the study area.');
});

test('info messages use polite status semantics', async () => {
	const screen = render(InlineMessage, {
		variant: 'info',
		title: 'Ready',
		description: 'Settings are complete.'
	});
	await expect.element(screen.getByRole('status')).toHaveTextContent('Ready');
});

test('renders optional actions', async () => {
	const screen = render(InlineMessage, {
		title: 'Review source',
		actionHref: '/settings/osm',
		actionLabel: 'Open OSM'
	});
	await expect
		.element(screen.getByRole('link', { name: 'Open OSM' }))
		.toHaveAttribute('href', '/settings/osm');
});
