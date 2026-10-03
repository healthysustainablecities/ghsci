import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';

import InlineMessage from './InlineMessage.svelte';

test('warning messages use alert semantics', async () => {
	const screen = await render(InlineMessage, {
		variant: 'warning',
		title: 'Study area required',
		description: 'Define and update the study area.'
	});
	await expect.element(screen.getByRole('alert')).toMatchTextContent('Study area required');
	await expect
		.element(screen.getByRole('alert'))
		.toMatchTextContent('Define and update the study area.');
});

test('info messages use polite status semantics', async () => {
	const screen = await render(InlineMessage, {
		variant: 'info',
		title: 'Ready',
		description: 'Settings are complete.'
	});
	await expect.element(screen.getByRole('status')).toMatchTextContent('Ready');
});

test('the close button is opt-in and calls onDismiss', async () => {
	let dismissed = 0;
	const screen = await render(InlineMessage, {
		variant: 'error',
		title: 'The analysis failed',
		onDismiss: () => (dismissed += 1)
	});
	await screen.getByRole('button', { name: 'Dismiss' }).click();
	expect(dismissed).toBe(1);
});

test('no close button without onDismiss', async () => {
	const screen = await render(InlineMessage, { title: 'Study area required' });
	await expect.element(screen.getByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument();
});

test('renders optional actions', async () => {
	const screen = await render(InlineMessage, {
		title: 'Review source',
		actionHref: '/settings/osm',
		actionLabel: 'Open OSM'
	});
	await expect
		.element(screen.getByRole('link', { name: 'Open OSM' }))
		.toHaveAttribute('href', '/settings/osm');
});
