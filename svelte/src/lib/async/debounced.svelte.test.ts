import { flushSync } from 'svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { debounced } from './debounced.svelte.js';

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

test('only the value that stood still arrives, and a write arrives at once', () => {
	let typed = $state('');
	let settled!: ReturnType<typeof debounced<string>>;
	const stop = $effect.root(() => {
		settled = debounced(() => typed, 300, '');
	});
	flushSync(() => (typed = 'Mi'));
	vi.advanceTimersByTime(299);
	flushSync(() => (typed = 'Milan'));
	vi.advanceTimersByTime(299);
	expect(settled.current).toBe('');
	vi.advanceTimersByTime(1);
	expect(settled.current).toBe('Milan');

	settled.current = 'Parma';
	expect(settled.current).toBe('Parma');

	flushSync(() => (typed = 'Turin'));
	stop();
	vi.advanceTimersByTime(300);
	expect(settled.current).toBe('Parma');
});
