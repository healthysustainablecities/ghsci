import { expect, test } from 'vitest';
import { render } from 'vitest-browser-svelte';
import BoundaryProbe from '#lib/test/BoundaryProbe.svelte';
import RenderFailure from './RenderFailure.svelte';

test('a render error stays local: fallback with the message, not a blank app', async () => {
	const screen = await render(BoundaryProbe, { props: { fail: true } });

	await expect.element(screen.getByText('The probe failed to render')).toBeInTheDocument();
	await expect.element(screen.getByText('tiles exploded')).toBeInTheDocument();
});

test('Try again re-renders the wrapped content once the cause has passed', async () => {
	const screen = await render(BoundaryProbe, { props: { fail: true } });

	await screen.getByRole('button', { name: 'Try again' }).click();

	await expect.element(screen.getByText('content rendered')).toBeInTheDocument();
});

test('a boundary under SvelteKit 3 gets an App.Error, and its message still shows', async () => {
	const screen = await render(RenderFailure, {
		props: {
			title: 'The probe failed to render',
			error: { status: 500, message: 'tiles exploded' },
			reset: () => {}
		}
	});

	await expect.element(screen.getByText('tiles exploded')).toBeInTheDocument();
});
