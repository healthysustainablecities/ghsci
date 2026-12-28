import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test } from 'vitest';
import LoadingState from './LoadingState.svelte';

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
// A message right after another goes on from it; here each starts afresh.
beforeEach(() => wait(250));

test('announces the message in a polite status region', async () => {
	const screen = await render(LoadingState, { message: 'Loading results…' });
	// The spinner is decorative (aria-hidden), so the region's content is the
	// message — not the spinner's "Loading" label.
	await expect.element(screen.getByRole('status')).toHaveTextContent('Loading results…');
});

test('inline size still renders the message in a status region', async () => {
	const screen = await render(LoadingState, { size: 'inline', message: 'Loading…' });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Loading…');
});

/** Each frame of `ms`: how much of the message and of the fade is to be seen. */
async function watch(ms: number) {
	const frames: { at: number; message: number; fade: number; text: string }[] = [];
	const from = performance.now();
	while (performance.now() - from < ms) {
		const [fade, message] = [...document.querySelectorAll('[data-slot="loading-state"] > div')];
		const seen = (node?: Element) => (node ? Number(getComputedStyle(node).opacity) : 0);
		frames.push({
			at: performance.now() - from,
			message: seen(message),
			fade: seen(fade),
			text: message?.textContent?.trim() ?? ''
		});
		await new Promise(requestAnimationFrame);
	}
	return frames;
}

test('over content, a quick load shows nothing at all', async () => {
	const screen = await render(LoadingState, { size: 'over', message: 'Loading A…', loading: true });
	const frames = watch(900);
	await wait(300);
	await screen.rerender({ loading: false });
	expect((await frames).every(({ message, fade }) => message === 0 && fade === 0)).toBe(true);
	expect(screen.container.querySelectorAll('[data-slot="loading-state"] > div')).toHaveLength(0);
});

test('over content, what has appeared stays long enough to be read, in its own words', async () => {
	const screen = await render(LoadingState, { size: 'over', message: 'Loading A…', loading: true });
	const watched = watch(1700);
	await wait(600);
	// Over almost as soon as it was said; and the caller has other words by now.
	await screen.rerender({ loading: false, message: 'Loading B…' });
	const frames = await watched;
	const seen = frames.filter(({ message }) => message > 0);
	expect(seen[0].at).toBeGreaterThan(400);
	expect(seen.at(-1)!.at - seen[0].at).toBeGreaterThan(350);
	expect(new Set(seen.map(({ text }) => text))).toEqual(new Set(['Loading A…']));
	expect(seen.some(({ fade }) => fade > 0.9)).toBe(true);
	expect(frames.at(-1)).toMatchObject({ message: 0, fade: 0 });
});

test('one wait right after another goes on from it, with no gap', async () => {
	const first = await render(LoadingState, { message: 'Opening project…' });
	await wait(750);
	await first.unmount();
	await render(LoadingState, { size: 'over', message: 'Loading map…', loading: true });
	const [frame] = await watch(1);
	expect(frame).toMatchObject({ message: 1, text: 'Loading map…' });
});
