import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';
import DeferredComponent from './DeferredComponent.svelte';
import Stub from '#lib/test/DeferredComponentStub.svelte';

test('activates a feature after mount and forwards its props', async () => {
	const load = vi.fn().mockResolvedValue({ default: Stub });
	const screen = await render(DeferredComponent, {
		props: {
			load,
			props: { label: 'Feature ready' },
			failureTitle: 'Feature failed',
			loadingMessage: 'Loading feature…'
		}
	});

	await expect.element(screen.getByText('Feature ready')).toBeInTheDocument();
	expect(load).toHaveBeenCalledOnce();
});

test('contains a failed import and retries it in place', async () => {
	const load = vi
		.fn()
		.mockRejectedValueOnce(new Error('chunk unavailable'))
		.mockResolvedValueOnce({ default: Stub });
	const screen = await render(DeferredComponent, {
		props: {
			load,
			props: { label: 'Recovered feature' },
			failureTitle: 'Feature failed'
		}
	});

	await expect.element(screen.getByText('Feature failed')).toBeInTheDocument();
	await expect.element(screen.getByText('chunk unavailable')).toBeInTheDocument();
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByText('Recovered feature')).toBeInTheDocument();
	expect(load).toHaveBeenCalledTimes(2);
});
