import { flushSync } from 'svelte';
import { expect, test } from 'vitest';

import { lastFailure } from './lastFailure.svelte.js';

test('a failure nobody was reading when it came is still known during the next try', () => {
	const query = $state({
		isError: false,
		isPending: true,
		error: null as unknown,
		errorUpdateCount: 0
	});
	let failure!: ReturnType<typeof lastFailure>;
	const stop = $effect.root(() => {
		failure = lastFailure(query);
	});
	flushSync();
	const error = new Error('down');
	Object.assign(query, { isError: true, isPending: false, error, errorUpdateCount: 1 });
	flushSync();
	Object.assign(query, { isError: false, isPending: true, error: null });
	flushSync();
	expect(failure.current).toBe(error);

	Object.assign(query, { isPending: false });
	flushSync();
	expect(failure.current).toBeNull();
	stop();
});
