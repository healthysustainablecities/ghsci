import { expect, test, vi } from 'vitest';

// The options are what is under test; TanStack's own polling is not.
vi.mock('@tanstack/svelte-query', async (importOriginal) => ({
	...(await importOriginal<typeof import('@tanstack/svelte-query')>()),
	createQuery: (options: () => unknown) => options(),
	useQueryClient: () => ({ invalidateQueries: vi.fn() })
}));
const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));

import { runHistoryQuery } from './runHistory.svelte.js';

test('a history the server could not give is a failed read, not a project with no history', async () => {
	get.mockResolvedValue({
		data: undefined,
		error: { detail: 'Bad gateway' },
		response: new Response(null, { status: 502 })
	});
	let query!: { queryFn: () => Promise<unknown> };
	const stop = $effect.root(() => {
		query = runHistoryQuery(() => 'p1') as unknown as typeof query;
	});
	await expect(query.queryFn()).rejects.toMatchObject({ status: 502 });
	stop();
});
