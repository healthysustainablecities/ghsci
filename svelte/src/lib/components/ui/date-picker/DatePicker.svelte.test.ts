// Two defects this component shipped with, both invisible to svelte-check and eslint
// and both only reproducible in a REAL browser (this is the `client` vitest project —
// Playwright chromium — not jsdom):
//
//   1. The calendar never opened. `{#each weekdays as weekday (weekday)}` keyed the
//      header row by the narrow weekday NAME, which repeats in every locale worth
//      naming (en-US `M T W T F S S`). Svelte threw `each_key_duplicate` inside the
//      popover content, so the trigger flipped to `aria-expanded="true"` and nothing
//      rendered — the button read as dead.
//   2. Typed dates flipped day and month. Display used the locale's order via
//      `Intl.DateTimeFormat`; the parser hardcoded dd/mm. Re-typing what the field
//      itself rendered (`03/05/2026` for 5 March, en-US) committed 3 May.
//
// Both tests are locale-agnostic on purpose: they assert against whatever
// `Intl.DateTimeFormat` renders here, so they hold on a CI box with a different
// default locale instead of quietly passing for the wrong reason.
import { render } from 'vitest-browser-svelte';
import { expect, test } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import DatePicker from './DatePicker.svelte';

const FORMAT = new Intl.DateTimeFormat(undefined, {
	day: '2-digit',
	month: '2-digit',
	year: 'numeric'
});

test('the calendar button opens a calendar', async () => {
	await render(DatePicker, { value: '20260817' });
	await userEvent.click(page.getByLabelText('Choose date').element());
	// The grid is what `each_key_duplicate` used to take down with it.
	await expect.element(page.getByRole('grid')).toBeInTheDocument();
});

test('re-typing the date the field rendered keeps that date', async () => {
	const seen: string[] = [];
	await render(DatePicker, { value: '20260817', onValueChange: (v: string) => seen.push(v) });
	const input = page.getByRole('textbox');
	// 5 March 2026 — day and month differ, so a dd/mm vs mm/dd swap cannot pass.
	const typed = FORMAT.format(new Date(2026, 2, 5));
	await userEvent.fill(input.element(), typed);
	expect({ locale: navigator.language, typed, got: seen.at(-1) }).toEqual({
		locale: navigator.language,
		typed,
		got: '20260305'
	});
});

test('the stored yyyymmdd form stays pasteable in any locale', async () => {
	const seen: string[] = [];
	await render(DatePicker, { value: '', onValueChange: (v: string) => seen.push(v) });
	await userEvent.fill(page.getByRole('textbox').element(), '20260305');
	expect(seen.at(-1)).toBe('20260305');
});
