import { render } from 'vitest-browser-svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import MapRangeControl from './MapRangeControl.svelte';

const base = {
	value: 600,
	min: 100,
	max: 2000,
	step: 50,
	stops: [400, 800, 1200, 1600, 2000],
	format: (v: number) => `${v} m · ${Math.round(v / 80)} min`,
	readout: '26.5 %',
	explanation: 'Text <b>26.5 %</b> of <b>600 m</b> & <img src=x onerror=alert(1)>',
	ariaLabel: 'Walking distance',
	lessLabel: 'Less',
	moreLabel: 'More'
};

const setup = async (over: Partial<typeof base> = {}) => {
	const onCommit = vi.fn();
	const screen = await render(MapRangeControl, { ...base, ...over, onCommit });
	const thumb = document.querySelector<HTMLElement>('[role="slider"]')!;
	const root = document.querySelector<HTMLElement>('[data-slot="slider"]')!;
	// No stylesheet in the test page, so the track has no layout: give it one
	// where 1 px is 1 m above `min`.
	const { min, max } = { ...base, ...over };
	vi.spyOn(root, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, max - min, 10));
	return { onCommit, thumb, root, screen };
};

/** clientX on the (mocked) slider track for metre value `v`. */
const xFor = (v: number) => v - base.min;
const pointer = (type: string, target: EventTarget, clientX: number) =>
	target.dispatchEvent(
		new PointerEvent(type, { bubbles: true, button: 0, clientX, pointerType: 'mouse' })
	);
const drag = (root: HTMLElement, to: number[]) => {
	pointer('pointerdown', root, xFor(to[0]));
	for (const v of to.slice(1)) pointer('pointermove', document, xFor(v));
};
const release = (root: HTMLElement, at: number) => pointer('pointerup', document, xFor(at));

afterEach(() => vi.useRealTimers());

describe('MapRangeControl', () => {
	it('keeps focus on a step button at the end, and sends nothing from there', async () => {
		const { onCommit } = await setup({ value: 150 });
		const less = document.querySelector<HTMLButtonElement>('[aria-label="Less"]')!;
		less.focus();
		less.click();
		await expect.poll(() => less.getAttribute('aria-disabled')).toBe('true');
		expect(less.disabled).toBe(false);
		expect(document.activeElement).toBe(less);
		less.click();
		expect(onCommit.mock.calls).toEqual([[100]]);
	});

	it('snaps to a stop released within 80 m', async () => {
		const { onCommit, root, thumb } = await setup({ step: 10 });
		drag(root, [830]);
		release(root, 830);
		await expect.poll(() => thumb.getAttribute('aria-valuenow')).toBe('800');
		expect(onCommit).toHaveBeenLastCalledWith(800);
	});

	it('does not snap farther than 80 m', async () => {
		const { onCommit, root, thumb } = await setup({ step: 10 });
		drag(root, [900]);
		release(root, 900);
		await expect.poll(() => thumb.getAttribute('aria-valuenow')).toBe('900');
		expect(onCommit).toHaveBeenLastCalledWith(900);
	});

	it('does not snap a keyboard step', async () => {
		const { onCommit, thumb } = await setup({ value: 750 });
		thumb.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
		expect(onCommit).toHaveBeenCalledExactlyOnceWith(800);
		thumb.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
		expect(onCommit).toHaveBeenLastCalledWith(850);
	});

	it('max equals the max prop', async () => {
		const { thumb } = await setup({ max: 1500 });
		expect(thumb.getAttribute('aria-valuemax')).toBe('1500');
		expect(thumb.getAttribute('aria-valuemin')).toBe('100');
		expect(thumb.getAttribute('aria-valuenow')).toBe('600');
		expect(thumb.getAttribute('aria-label')).toBe('Walking distance');
		// The 2000 stop is beyond max: no dot for it.
		expect(document.querySelector('[data-stop="2000"]')).toBeNull();
		expect(document.querySelectorAll('[data-stop]')).toHaveLength(3);
	});

	it('commits once per drag after the debounce', async () => {
		const { onCommit, root } = await setup();
		vi.useFakeTimers();
		drag(root, [1000, 1050, 1100, 1150, 1300]);
		vi.advanceTimersByTime(149);
		expect(onCommit).not.toHaveBeenCalled();
		vi.advanceTimersByTime(1);
		expect(onCommit).toHaveBeenCalledExactlyOnceWith(1300);
		release(root, 1300);
		expect(onCommit).toHaveBeenCalledOnce();
	});

	it('commits on release without waiting for the debounce', async () => {
		const { onCommit, root } = await setup();
		vi.useFakeTimers();
		drag(root, [1000, 1300]);
		release(root, 1300);
		expect(onCommit).toHaveBeenCalledExactlyOnceWith(1300);
		vi.advanceTimersByTime(500);
		expect(onCommit).toHaveBeenCalledOnce();
	});

	it('opens the explanation on mouse hover and on tap', async () => {
		await setup();
		const trigger = document.querySelector<HTMLButtonElement>('[data-slot="popover-trigger"]')!;
		expect(trigger.tagName).toBe('BUTTON');
		const content = () => document.querySelector('[data-slot="popover-content"]');

		trigger.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }));
		await expect.poll(content).not.toBeNull();
		// Click while hover-open pins it rather than closing it.
		trigger.click();
		await new Promise((r) => setTimeout(r, 50));
		expect(content()).not.toBeNull();
		// Escaped, with only <b> kept.
		expect(content()!.querySelectorAll('b')).toHaveLength(2);
		expect(content()!.querySelector('img')).toBeNull();
		expect(content()!.textContent).toContain('<img src=x onerror=alert(1)>');

		trigger.click();
		await expect.poll(content).toBeNull();
		// A tap (touch) does not open on pointerenter; the click does.
		trigger.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'touch' }));
		await new Promise((r) => setTimeout(r, 50));
		expect(content()).toBeNull();
		trigger.click();
		await expect.poll(content).not.toBeNull();
	});

	it('renders the readout as plain text when there is nothing to explain', async () => {
		await setup({ explanation: '' });
		expect(document.querySelector('[data-slot="popover-trigger"]')).toBeNull();
		const control = document.querySelector<HTMLElement>('[data-slot="map-range-control"]')!;
		// The phone's step buttons are not shown here.
		expect(control.querySelector('button:not([data-slot="button"])')).toBeNull();
		expect(control.textContent).toContain('26.5 %');
	});

	it('shows no label, icon or marker besides value and readout', async () => {
		await setup();
		const control = document.querySelector<HTMLElement>('[data-slot="map-range-control"]')!;
		expect(control.textContent!.replace(/\s+/g, ' ').trim()).toBe('600 m · 8 min 26.5 %');
		expect(control.querySelector('svg:not(button svg), img')).toBeNull();
		// Track children: the slider plus one dot per stop, nothing else.
		const dots = control.querySelectorAll('[data-stop]');
		expect(dots).toHaveLength(5);
	});

	it('commits a drag back to a value the parent replaced', async () => {
		const { onCommit, root, screen } = await setup({ step: 10 });
		drag(root, [1300]);
		release(root, 1300);
		expect(onCommit).toHaveBeenLastCalledWith(1300);
		// The parent restores another value (e.g. from localStorage)...
		await screen.rerender({ value: 600 });
		// ...and dragging back to 1300 must still be sent.
		drag(root, [1300]);
		release(root, 1300);
		expect(onCommit).toHaveBeenCalledTimes(2);
		expect(onCommit).toHaveBeenLastCalledWith(1300);
	});

	it('a cancelled drag does not snap the next keyboard step', async () => {
		const { onCommit, root, thumb } = await setup({ value: 700 });
		pointer('pointerdown', root, xFor(700));
		document.dispatchEvent(new PointerEvent('pointercancel', { bubbles: true }));
		thumb.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
		// 750 is within 80 m of the 800 stop: a stuck drag flag would snap it.
		expect(onCommit).toHaveBeenLastCalledWith(750);
		await expect.poll(() => thumb.getAttribute('aria-valuenow')).toBe('750');
	});

	it('closes an unpinned explanation when the mouse leaves', async () => {
		await setup();
		const trigger = document.querySelector<HTMLButtonElement>('[data-slot="popover-trigger"]')!;
		const content = () => document.querySelector('[data-slot="popover-content"]');
		trigger.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }));
		await expect.poll(content).not.toBeNull();
		trigger.dispatchEvent(
			new PointerEvent('pointerleave', { pointerType: 'mouse', clientX: 2000, clientY: 2000 })
		);
		await expect.poll(content, { timeout: 2000 }).toBeNull();
	});
});
