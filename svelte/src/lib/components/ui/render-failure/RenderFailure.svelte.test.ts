import { expect, test } from 'vitest';
import { render } from 'vitest-browser-svelte';
import BoundaryProbe from '$lib/test/BoundaryProbe.svelte';

test('a render error stays local: fallback with the message, not a blank app', async () => {
	const screen = render(BoundaryProbe, { props: { fail: true } });

	await expect.element(screen.getByText('The probe failed to render')).toBeInTheDocument();
	await expect.element(screen.getByText('tiles exploded')).toBeInTheDocument();
});

test('Try again re-renders the wrapped content once the cause has passed', async () => {
	const screen = render(BoundaryProbe, { props: { fail: true } });

	await screen.getByRole('button', { name: 'Try again' }).click();

	await expect.element(screen.getByText('content rendered')).toBeInTheDocument();
});
