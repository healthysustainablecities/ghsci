import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import LoadingState from './LoadingState.svelte';

test('announces the message in a polite status region', async () => {
	const screen = await render(LoadingState, { message: 'Loading results…' });
	const status = screen.getByRole('status');
	await expect.element(status).toBeInTheDocument();
	// The spinner is decorative (aria-hidden), so the region's content is the
	// message — not the spinner's "Loading" label.
	await expect.element(status).toHaveTextContent('Loading results…');
});

test('renders an optional description (page size)', async () => {
	const screen = await render(LoadingState, {
		message: 'Loading',
		description: 'Preparing the map, summary and distribution.'
	});
	await expect
		.element(screen.getByText('Preparing the map, summary and distribution.'))
		.toBeInTheDocument();
});

test('inline size still renders the message in a status region', async () => {
	const screen = await render(LoadingState, { size: 'inline', message: 'Loading…' });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Loading…');
});
