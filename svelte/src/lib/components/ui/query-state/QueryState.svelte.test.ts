import { render } from 'vitest-browser-svelte';
import { createRawSnippet } from 'svelte';
import { expect, test, vi } from 'vitest';
import QueryState from './QueryState.svelte';

const text = (words: string) => createRawSnippet(() => ({ render: () => `<p>${words}</p>` }));
const base = {
	loadingMessage: 'Loading invitations…',
	emptyState: text('No invitations yet'),
	children: text('The list')
};

test('says "empty" only once the read has answered', async () => {
	const screen = await render(QueryState, { ...base, loading: true, empty: true });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Loading invitations…');
	expect(screen.getByText('No invitations yet').query()).toBeNull();

	await screen.rerender({ loading: false });
	await expect.element(screen.getByText('No invitations yet')).toBeVisible();
	await screen.rerender({ empty: false });
	await expect.element(screen.getByText('The list')).toBeVisible();
});

test('a failure is not an empty list, and can be tried again', async () => {
	const onretry = vi.fn();
	const screen = await render(QueryState, {
		...base,
		loading: false,
		empty: true,
		failed: 'Could not load invitations.',
		onretry
	});
	expect(screen.getByText('No invitations yet').query()).toBeNull();
	await screen.getByRole('button', { name: 'Try again' }).click();
	expect(onretry).toHaveBeenCalledOnce();
});
