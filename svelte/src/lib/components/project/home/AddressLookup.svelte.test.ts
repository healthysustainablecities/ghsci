import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { page, userEvent } from 'vitest/browser';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { FOUND } from '#lib/test/addressLookup.js';
import { metricsOf } from '#lib/test/topics.js';
import { topicViews } from './topics.js';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { POST: post } }));

import Harness from './AddressLookupTestHarness.svelte';

/** The Overview's measures of walks, in its order. */
const FIGURES = [
	'fresh_food_market',
	'convenience',
	'pt_any',
	'pt_gtfs_freq_20',
	'public_open_space_any',
	'public_open_space_large',
	'restaurant',
	'cafe',
	'bar'
].map((key) => ({ slug: `pop_pct_access_500m_${key}_score`, value: 50 }));
const measures = topicViews({
	metrics: metricsOf(FIGURES.map(({ slug }) => slug)),
	figures: FIGURES,
	heatWindow: null,
	config: defaultProjectDraft(),
	outdated: false
}).flatMap(({ measures }) => measures);

const ok = (data: unknown) => ({ data, error: undefined, response: new Response() });
const refused = (status: number, code?: string) => ({
	data: undefined,
	error: { status, code, detail: 'raw problem detail' },
	response: new Response(null, { status })
});
beforeEach(async () => {
	// The card beside the map's.
	await page.viewport(1280, 800);
	post.mockReset();
	post.mockResolvedValue(ok(FOUND));
});

const mount = (props: { onpick?: (slug: string) => void; wide?: boolean } = {}) =>
	render(Harness, { projectId: 'p1', city: 'Las Palmas', measures, wide: true, ...props });
type Screen = Awaited<ReturnType<typeof mount>>;
const field = (screen: Screen) => screen.getByRole('textbox', { name: 'Search an address' });
const pin = (screen: Screen) => screen.getByTestId('pin').element().textContent;
const answered = (screen: Screen) => screen.getByTestId('answered').element().textContent;
/** What stands under the field, once there is an answer. */
const answer = (screen: Screen) => screen.getByTestId('address-answer');

async function look(screen: Screen, address = 'Triana 50') {
	await field(screen).fill(address);
	await userEvent.keyboard('{Enter}');
}

test('typing sends nothing; Enter sends one request, the address in its body', async () => {
	const screen = await mount();
	await field(screen).fill('  Triana 50 ');
	expect(post).not.toHaveBeenCalled();

	await userEvent.keyboard('{Enter}');
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	expect(post).toHaveBeenCalledTimes(1);
	const [path, options] = post.mock.calls[0];
	expect(path).toBe('/api/v1/projects/{project_id}/address-lookup');
	expect(options.params).toEqual({ path: { project_id: 'p1' } });
	expect(options.body).toEqual({ address: 'Triana 50' });
	// The answer is announced: the reader lands on it.
	expect(document.activeElement).toBe(answer(screen).element());
	expect(pin(screen)).toBe('7.02,45.05');
	expect(answered(screen)).toBe('true');
});

test('the button looks up too, and an empty field does not', async () => {
	const screen = await mount();
	const button = screen.getByRole('button', { name: 'Look up address' });
	await field(screen).fill('   ');
	await button.click();
	expect(post).not.toHaveBeenCalled();
	await field(screen).fill('Triana 50');
	await button.click();
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	expect(post).toHaveBeenCalledTimes(1);
});

test('the browser is asked not to keep or check what is typed', async () => {
	const input = field(await mount()).element();
	expect(input.getAttribute('autocomplete')).toBe('off');
	expect(input.getAttribute('spellcheck')).toBe('false');
	// Nameless, it cannot reach an address bar through a native submit.
	expect(input.hasAttribute('name')).toBe(false);
});

test('an address deleted while it is looked up leaves no field open on a phone', async () => {
	post.mockReturnValue(new Promise(() => {}));
	const screen = await mount();
	await look(screen);
	await field(screen).fill('');
	// The window narrows to a phone's: at rest, its button.
	await screen.rerender({ wide: false });
	await expect.element(screen.getByRole('button', { name: 'Search', exact: true })).toBeVisible();
	expect(field(screen).query()).toBeNull();
});

test('a second submit while one is pending sends nothing', async () => {
	let reply!: (value: unknown) => void;
	post.mockReturnValue(new Promise((resolve) => (reply = resolve)));
	const screen = await mount();
	await look(screen);
	await expect.element(screen.getByText('Looking up the address…')).toBeInTheDocument();
	await userEvent.keyboard('{Enter}');
	(screen.getByRole('button', { name: 'Look up address' }).element() as HTMLElement).click();
	expect(post).toHaveBeenCalledTimes(1);
	reply(ok(FOUND));
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	expect(screen.getByText('Looking up the address…').query()).toBeNull();
});

for (const [way, close] of [
	['Escape', () => userEvent.keyboard('{Escape}')],
	[
		'the clear button of the search',
		(screen: Screen) => screen.getByRole('button', { name: 'Clear address' }).click()
	],
	['deleting the text', (screen: Screen) => field(screen).fill('')]
] as const) {
	test(`${way} takes the answer, its pin and its rows, forgets the address, and returns to the field`, async () => {
		const screen = await mount();
		await look(screen);
		await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
		await close(screen);
		await expect.element(answer(screen)).not.toBeInTheDocument();
		expect(pin(screen)).toBe('');
		expect(answered(screen)).toBe('false');
		await expect.element(field(screen)).toHaveValue('');
		expect(document.activeElement).toBe(field(screen).element());
	});
}

test('the clear button is there only when there is something to clear, and stops a lookup', async () => {
	post.mockReturnValue(new Promise(() => {}));
	const screen = await mount();
	const button = screen.getByRole('button', { name: 'Clear address' });
	expect(button.query()).toBeNull();
	await look(screen);
	await button.click();
	expect(post.mock.calls[0][1].signal.aborted).toBe(true);
	await expect.element(field(screen)).toHaveValue('');
	await expect.element(button).not.toBeInTheDocument();
});

test('an answer to a lookup that was closed changes nothing, even after a newer one', async () => {
	const answers: ((value: unknown) => void)[] = [];
	post.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
	const screen = await mount();
	await look(screen, 'First');
	await userEvent.keyboard('{Escape}');
	expect(post.mock.calls[0][1].signal.aborted).toBe(true);
	answers[0](ok({ ...FOUND, label: 'First' }));
	await new Promise((resolve) => setTimeout(resolve, 20));
	expect(answer(screen).query()).toBeNull();
	expect(pin(screen)).toBe('');

	await look(screen, 'Second');
	await userEvent.keyboard('{Escape}');
	await look(screen, 'Third');
	answers[2](ok({ ...FOUND, label: 'Third' }));
	await expect.element(answer(screen)).toMatchTextContent(/Third/);
	answers[1](ok({ ...FOUND, label: 'Second' }));
	await new Promise((resolve) => setTimeout(resolve, 20));
	await expect.element(answer(screen)).toMatchTextContent(/Third/);
});

test('another project starts with no answer, no pin and an empty field', async () => {
	const screen = await mount();
	await look(screen);
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	await screen.rerender({ projectId: 'p2' });
	await expect.element(answer(screen)).not.toBeInTheDocument();
	expect(pin(screen)).toBe('');
	await expect.element(field(screen)).toHaveValue('');
});

test('leaving the map takes the pin and a pending lookup with it', async () => {
	const screen = await mount();
	await look(screen);
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	await screen.rerender({ shown: false });
	expect(pin(screen)).toBe('');
});

for (const [name, reply, message] of [
	['a run', refused(409, 'pipeline_running'), /unavailable while an analysis is running/],
	['no analysis', refused(409, 'precondition_failed'), /needs the results of an analysis/],
	['the geocoder', refused(503, 'geocoder_unavailable'), /address service is busy/],
	['a rate limit', refused(429), /Too many address lookups/],
	['a server fault', refused(500, 'internal_error'), /could not be looked up/],
	['the network', new TypeError('Failed to fetch'), /server did not answer/]
] as const) {
	test(`refused by ${name}: a plain message under the field, and the address stays to retry`, async () => {
		post.mockImplementation(async () => {
			if (reply instanceof Error) throw reply;
			return reply;
		});
		const screen = await mount();
		await look(screen);
		await expect.element(answer(screen)).toMatchTextContent(message);
		expect(document.activeElement).toBe(answer(screen).element());
		expect(screen.getByText(/raw problem|Failed to fetch/).query()).toBeNull();
		expect(pin(screen)).toBe('');
		await expect.element(field(screen)).toHaveValue('Triana 50');
	});
}

test('an address that is not found has no pin', async () => {
	post.mockResolvedValue(ok({ status: 'not_found', rows: [] }));
	const screen = await mount();
	await look(screen);
	await expect.element(answer(screen)).toMatchTextContent(/Address not found/);
	expect(pin(screen)).toBe('');
	expect(answered(screen)).toBe('true');
});

test('nothing typed or found is kept in the browser’s storage or address', async () => {
	const screen = await mount();
	await look(screen, 'Triana 50');
	await expect.element(answer(screen)).toMatchTextContent(/Calle Mayor de Triana 50/);
	const kept = JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]);
	expect(kept).not.toContain('Triana');
});

const rows = (screen: Screen) => answer(screen).getByRole('listitem').elements();
const row = (screen: Screen, name: string) =>
	answer(screen).getByRole('button', { name: new RegExp(`^${name}`) });

test('an answer lists the five shortest walks, then the rest on request', async () => {
	const screen = await mount();
	await look(screen);
	await expect
		.element(answer(screen).getByRole('button', { pressed: false }).first())
		.toBeVisible();
	const names = () =>
		rows(screen).map((row) => row.textContent?.trim().replace(/\s*[\d<>].*$/, ''));
	// Not the page's order: 38 m, 72 m, 96 m, 155 m, 165 m.
	expect(names().slice(0, 3)).toEqual(['Any public open space', 'Café', 'Restaurant']);
	expect(rows(screen)).toHaveLength(5);
	expect(row(screen, 'Food market').query()).toBeNull();
	await answer(screen).getByRole('button', { name: '4 more' }).click();
	expect(rows(screen)).toHaveLength(9);
	await expect.element(row(screen, 'Food market')).toMatchTextContent(/3 min/);
	// Out of reach: after every walk there is.
	expect(names().at(-1)).toBe('Large public open space');
	await answer(screen).getByRole('button', { name: 'Show fewer' }).click();
	expect(rows(screen)).toHaveLength(5);
});

test('five or fewer walks: no "more" button', async () => {
	post.mockResolvedValue(ok({ ...FOUND, rows: FOUND.rows.slice(0, 4) }));
	const screen = await mount();
	await look(screen);
	await expect.element(row(screen, 'Food market')).toBeVisible();
	expect(rows(screen)).toHaveLength(4);
	expect(
		answer(screen)
			.getByRole('button', { name: /more|fewer/ })
			.query()
	).toBeNull();
});

test('a row puts its category on the map', async () => {
	const onpick = vi.fn();
	const screen = await mount({ onpick });
	await look(screen);
	await row(screen, 'Public transport stop').click();
	expect(onpick).toHaveBeenCalledWith('pop_pct_access_500m_pt_any_score');
	await expect
		.element(row(screen, 'Public transport stop'))
		.toHaveAttribute('aria-pressed', 'true');
	await expect.element(row(screen, 'Café')).toHaveAttribute('aria-pressed', 'false');
});

test('a walk beyond the search limit reads "> 500 m"', async () => {
	post.mockResolvedValue(
		ok({ ...FOUND, rows: [{ key: 'fresh_food_market', distance_m: null, horizon_m: 500 }] })
	);
	const screen = await mount();
	await look(screen);
	await expect.element(row(screen, 'Food market')).toMatchTextContent(/> 500 m/);
});

test('a category the Overview does not show has no row', async () => {
	post.mockResolvedValue(
		ok({
			...FOUND,
			rows: [{ key: 'pt_gtfs_freq_30', distance_m: 10, horizon_m: 500 }, FOUND.rows[0]]
		})
	);
	const screen = await mount();
	await look(screen);
	await expect.element(row(screen, 'Food market')).toBeVisible();
	expect(rows(screen)).toHaveLength(1);
});

test('an answer with no category of the page: the address and the street point, and no rows', async () => {
	post.mockResolvedValue(ok({ ...FOUND, rows: [] }));
	const screen = await mount();
	await look(screen);
	await expect.element(answer(screen).getByText(FOUND.label!)).toBeVisible();
	await expect.element(answer(screen).getByText('Nearest street point 14 m away')).toBeVisible();
	expect(rows(screen)).toHaveLength(0);
	expect(answer(screen).getByRole('button').query()).toBeNull();
});

test('Details holds the street point and the note', async () => {
	const screen = await mount();
	await look(screen);
	const details = answer(screen).getByRole('button', { name: 'Details' });
	await expect.element(details).toHaveAttribute('aria-expanded', 'false');
	expect(
		answer(screen)
			.getByText(/Nearest street point/)
			.query()
	).toBeNull();
	await details.click();
	await expect.element(details).toHaveAttribute('aria-expanded', 'true');
	await expect
		.element(answer(screen))
		.toMatchTextContent(/Nearest street point 14 m away\.\s+Walks follow the streets/);
});

test('clearing closes the list: the next answer has five rows', async () => {
	const screen = await mount();
	await look(screen);
	await answer(screen).getByRole('button', { name: '4 more' }).click();
	await answer(screen).getByRole('button', { name: 'Details' }).click();
	await screen.getByRole('button', { name: 'Clear address' }).click();
	await look(screen);
	await expect.element(row(screen, 'Café')).toBeVisible();
	expect(rows(screen)).toHaveLength(5);
	expect(
		answer(screen)
			.getByText(/Nearest street point/)
			.query()
	).toBeNull();
});

describe('phone', () => {
	beforeEach(() => page.viewport(375, 812));
	const phone = () => mount({ wide: false });
	const opener = (screen: Screen) => screen.getByRole('button', { name: 'Search', exact: true });
	const bar = (screen: Screen) => screen.getByRole('button', { name: 'Change address' });
	const sheet = (screen: Screen) => screen.getByRole('region');
	const sheetHeight = (screen: Screen) =>
		Number(screen.getByTestId('sheet-height').element().textContent);
	const high = (of: { element: () => Element }) => of.element().getBoundingClientRect().height;
	async function find(screen: Screen, address = 'Via Roma 1') {
		await opener(screen).click();
		await look(screen, address);
		await expect.element(bar(screen)).toBeVisible();
	}

	test('Search opens the field, and an answer becomes the top bar and a sheet', async () => {
		const screen = await phone();
		expect(field(screen).query()).toBeNull();
		await opener(screen).click();
		await expect.element(field(screen)).toHaveFocus();
		await expect.element(opener(screen)).not.toBeInTheDocument();
		await look(screen, 'Via Roma 1');
		await expect.element(bar(screen)).toHaveTextContent(FOUND.label!);
		await expect.element(bar(screen)).toHaveAccessibleName(`${FOUND.label}, Change address`);
		await expect.element(field(screen)).not.toBeInTheDocument();
		// Fewer than on a wide screen: the map keeps more of a phone.
		expect(sheet(screen).getByRole('listitem').elements()).toHaveLength(3);
		// The sheet is named by what it answers; the address is shown once, in the bar.
		await expect.element(sheet(screen)).toHaveAccessibleName(FOUND.label!);
		expect(sheet(screen).getByText(FOUND.label!).query()).toBeNull();
		await expect.element(row(screen, 'Any public open space')).toHaveFocus();
		// Not a dialog: the map over it stays in use.
		expect(screen.getByRole('dialog').query()).toBeNull();
		expect(sheetHeight(screen)).toBe(sheet(screen).element().clientHeight);
	});

	test('the bar opens the field again with the address in it', async () => {
		const screen = await phone();
		await find(screen);
		await bar(screen).click();
		await expect.element(field(screen)).toHaveValue('Via Roma 1');
		await expect.element(field(screen)).toHaveFocus();
		await expect.element(bar(screen)).not.toBeInTheDocument();
		// The walks and the pin stand until another address is looked up.
		expect(pin(screen)).toBe('7.02,45.05');
		expect(rows(screen)).toHaveLength(3);
	});

	for (const [way, leave] of [
		['X', (screen: Screen) => screen.getByRole('button', { name: 'Clear address' }).click()],
		['Escape', () => userEvent.keyboard('{Escape}')]
	] as const) {
		test(`${way} returns to the Search button, and the pin goes`, async () => {
			const screen = await phone();
			await find(screen);
			await leave(screen);
			await expect.element(opener(screen)).toHaveFocus();
			expect(pin(screen)).toBe('');
			expect(answered(screen)).toBe('false');
			expect(sheet(screen).query()).toBeNull();
			await opener(screen).click();
			await expect.element(field(screen)).toHaveValue('');
		});

		test(`closing the field without a search returns to the Search button: ${way}`, async () => {
			const screen = await phone();
			await opener(screen).click();
			await leave(screen);
			await expect.element(opener(screen)).toHaveFocus();
			expect(field(screen).query()).toBeNull();
			expect(post).not.toHaveBeenCalled();
		});
	}

	test('no answer shows its line and "Search again"', async () => {
		post.mockResolvedValue(ok({ status: 'not_found', rows: [] }));
		const screen = await phone();
		await find(screen, 'Nowhere 1');
		await expect.element(bar(screen)).toHaveTextContent('Nowhere 1');
		await expect.element(sheet(screen).getByText('Address not found')).toBeVisible();
		await expect.element(answer(screen)).toHaveFocus();
		const again = sheet(screen).getByRole('button', { name: 'Search again' });
		expect(high(again)).toBeGreaterThanOrEqual(44);
		await again.click();
		await expect.element(field(screen)).toHaveValue('Nowhere 1');
		await expect.element(field(screen)).toHaveFocus();
		expect(sheet(screen).query()).toBeNull();
	});

	test('outside the study area: the line, the pin, and a bar that clears both', async () => {
		post.mockResolvedValue(ok({ ...FOUND, status: 'outside', snap_m: null, rows: [] }));
		const screen = await phone();
		await find(screen);
		await expect.element(sheet(screen).getByText(/Outside the study area/)).toBeVisible();
		expect(pin(screen)).toBe('7.02,45.05');
		await screen.getByRole('button', { name: 'Clear address' }).click();
		await expect.element(opener(screen)).toBeVisible();
		expect(pin(screen)).toBe('');
	});

	test('an answer with no category of the page: the street point, and nothing to retry', async () => {
		post.mockResolvedValue(ok({ ...FOUND, rows: [] }));
		const screen = await phone();
		await find(screen);
		await expect.element(bar(screen)).toHaveTextContent(FOUND.label!);
		await expect.element(sheet(screen).getByText(/Nearest street point/)).toBeVisible();
		expect(sheet(screen).getByRole('button').query()).toBeNull();
	});

	test('the page is told of the whole list, and a sheet that is gone takes no room', async () => {
		const screen = await phone();
		const all = () => screen.getByTestId('all').element().textContent;
		await find(screen);
		await expect.poll(() => sheetHeight(screen)).toBeGreaterThan(0);
		expect(all()).toBe('false');
		await answer(screen).getByRole('button', { name: '6 more' }).click();
		expect(all()).toBe('true');
		await screen.getByRole('button', { name: 'Clear address' }).click();
		expect(all()).toBe('false');
		expect(sheetHeight(screen)).toBe(0);
	});

	test('every target is at least 44 px high', async () => {
		const screen = await phone();
		// A square with its icon alone: the row is the page's bar's.
		expect(opener(screen).element().textContent.trim()).toBe('');
		expect(opener(screen).element().getBoundingClientRect().width).toBeLessThanOrEqual(46);
		expect(high(opener(screen))).toBeGreaterThanOrEqual(44);
		await opener(screen).click();
		expect(high(screen.getByRole('button', { name: 'Clear address' }))).toBeGreaterThanOrEqual(44);
		expect(high(screen.getByRole('button', { name: 'Look up address' }))).toBeGreaterThanOrEqual(
			44
		);
		await look(screen);
		await expect.element(bar(screen)).toBeVisible();
		for (const target of [
			bar(screen),
			screen.getByRole('button', { name: 'Clear address' }),
			row(screen, 'Café'),
			answer(screen).getByRole('button', { name: '6 more' }),
			answer(screen).getByRole('button', { name: 'Details' })
		])
			expect(high(target)).toBeGreaterThanOrEqual(44);
	});

	test('the whole list scrolls inside the sheet, which leaves the map in sight', async () => {
		const screen = await phone();
		await find(screen);
		const before = sheetHeight(screen);
		await answer(screen).getByRole('button', { name: '6 more' }).click();
		await answer(screen).getByRole('button', { name: 'Details' }).click();
		await expect.poll(() => sheetHeight(screen)).toBeGreaterThan(before);
		// The harness's map is 640 px high.
		expect(high(sheet(screen))).toBeLessThanOrEqual(640 * 0.6 + 1);
		const list = answer(screen).element();
		expect(list.scrollHeight).toBeGreaterThan(list.clientHeight);
		list.scrollTop = list.scrollHeight;
		expect(list.scrollTop).toBeGreaterThan(0);
	});
});
