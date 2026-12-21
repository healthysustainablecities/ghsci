import '../../../../app.css';
import { render } from 'vitest-browser-svelte';
import { userEvent } from 'vitest/browser';
import { beforeEach, expect, test, vi } from 'vitest';
import { FOUND } from '#lib/test/addressLookup.js';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { POST: post } }));

import Harness from './AddressLookupTestHarness.svelte';

const ok = (data: unknown) => ({ data, error: undefined, response: new Response() });
const refused = (status: number, code?: string) => ({
	data: undefined,
	error: { status, code, detail: 'raw problem detail' },
	response: new Response(null, { status })
});
const region = {
	type: 'Polygon' as const,
	coordinates: [
		[
			[7, 45],
			[7.1, 45],
			[7.1, 45.1],
			[7, 45]
		]
	]
};

beforeEach(() => {
	post.mockReset();
	post.mockResolvedValue(ok(FOUND));
});

const mount = (projectId = 'p1') => render(Harness, { projectId, city: 'Las Palmas', region });
type Screen = Awaited<ReturnType<typeof mount>>;
const field = (screen: Screen) => screen.getByRole('textbox', { name: 'Search an address' });
const pin = (screen: Screen) => screen.getByTestId('pin').element().textContent;
const FOUND_NAME = { name: 'Calle Mayor de Triana 50' };

async function look(screen: Screen, address = 'Triana 50') {
	await field(screen).fill(address);
	await userEvent.keyboard('{Enter}');
}

test('typing sends nothing; Enter sends one request, the address in its body', async () => {
	const screen = await mount();
	await field(screen).fill('  Triana 50 ');
	expect(post).not.toHaveBeenCalled();

	await userEvent.keyboard('{Enter}');
	const heading = screen.getByRole('heading', FOUND_NAME);
	await expect.element(heading).toBeVisible();
	expect(post).toHaveBeenCalledTimes(1);
	const [path, options] = post.mock.calls[0];
	expect(path).toBe('/api/v1/projects/{project_id}/address-lookup');
	expect(options.params).toEqual({ path: { project_id: 'p1' } });
	expect(options.body).toEqual({ address: 'Triana 50' });
	// The answer is announced: the reader lands on it.
	expect(document.activeElement).toBe(heading.element());
	expect(pin(screen)).toBe('7.02,45.05');
});

test('the button looks up too, and an empty field does not', async () => {
	const screen = await mount();
	const button = screen.getByRole('button', { name: 'Look up address' });
	await field(screen).fill('   ');
	await button.click();
	expect(post).not.toHaveBeenCalled();
	await field(screen).fill('Triana 50');
	await button.click();
	await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
	expect(post).toHaveBeenCalledTimes(1);
});

test('the browser is asked not to keep or check what is typed', async () => {
	const input = field(await mount()).element();
	expect(input.getAttribute('autocomplete')).toBe('off');
	expect(input.getAttribute('spellcheck')).toBe('false');
	// Nameless, it cannot reach an address bar through a native submit.
	expect(input.hasAttribute('name')).toBe(false);
});

test('a second submit while one is pending sends nothing', async () => {
	let answer!: (value: unknown) => void;
	post.mockReturnValue(new Promise((resolve) => (answer = resolve)));
	const screen = await mount();
	await look(screen);
	await expect.element(screen.getByText('Looking up the address…')).toBeInTheDocument();
	await userEvent.keyboard('{Enter}');
	(screen.getByRole('button', { name: 'Look up address' }).element() as HTMLElement).click();
	expect(post).toHaveBeenCalledTimes(1);
	answer(ok(FOUND));
	await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
	expect(screen.getByText('Looking up the address…').query()).toBeNull();
});

for (const [way, close] of [
	['Escape', () => userEvent.keyboard('{Escape}')],
	[
		'the close button',
		(screen: Screen) => screen.getByRole('button', { name: 'Close address card' }).click()
	],
	[
		'the clear button of the search',
		(screen: Screen) => screen.getByRole('button', { name: 'Clear address' }).click()
	],
	['deleting the text', (screen: Screen) => field(screen).fill('')]
] as const) {
	test(`${way} hides the card and its pin, forgets the address, and returns to the field`, async () => {
		const screen = await mount();
		await look(screen);
		await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
		await close(screen);
		await expect.element(screen.getByRole('heading', FOUND_NAME)).not.toBeInTheDocument();
		expect(pin(screen)).toBe('');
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
	expect(screen.getByRole('heading').query()).toBeNull();
	expect(pin(screen)).toBe('');

	await look(screen, 'Second');
	await userEvent.keyboard('{Escape}');
	await look(screen, 'Third');
	answers[2](ok({ ...FOUND, label: 'Third' }));
	await expect.element(screen.getByRole('heading', { name: 'Third' })).toBeVisible();
	answers[1](ok({ ...FOUND, label: 'Second' }));
	await new Promise((resolve) => setTimeout(resolve, 20));
	await expect.element(screen.getByRole('heading', { name: 'Third' })).toBeVisible();
});

test('another project starts with no card, no pin and an empty field', async () => {
	const screen = await mount();
	await look(screen);
	await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
	await screen.rerender({ projectId: 'p2' });
	await expect.element(screen.getByRole('heading', FOUND_NAME)).not.toBeInTheDocument();
	expect(pin(screen)).toBe('');
	await expect.element(field(screen)).toHaveValue('');
});

test('leaving the map takes the pin and a pending lookup with it', async () => {
	const screen = await mount();
	await look(screen);
	await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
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
	test(`refused by ${name}: a plain message in the card, and the address stays to retry`, async () => {
		post.mockImplementation(async () => {
			if (reply instanceof Error) throw reply;
			return reply;
		});
		const screen = await mount();
		await look(screen);
		const heading = screen.getByRole('heading', { name: message });
		await expect.element(heading).toBeVisible();
		expect(document.activeElement).toBe(heading.element());
		expect(screen.getByText(/raw problem|Failed to fetch/).query()).toBeNull();
		expect(pin(screen)).toBe('');
		await expect.element(field(screen)).toHaveValue('Triana 50');
	});
}

test('an address that is not found has no pin', async () => {
	post.mockResolvedValue(ok({ status: 'not_found', rows: [] }));
	const screen = await mount();
	await look(screen);
	await expect.element(screen.getByRole('heading', { name: 'Address not found' })).toBeVisible();
	expect(pin(screen)).toBe('');
});

test('nothing typed or found is kept in the browser’s storage or address', async () => {
	const screen = await mount();
	await look(screen, 'Triana 50');
	await expect.element(screen.getByRole('heading', FOUND_NAME)).toBeVisible();
	const kept = JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]);
	expect(kept).not.toContain('Triana');
});

test('on a wide screen the card stands on the side away from its pin', async () => {
	const screen = await mount();
	for (const [lon, side] of [
		[7.02, 'right'],
		[7.08, 'left']
	] as const) {
		post.mockResolvedValue(ok({ ...FOUND, lon }));
		await look(screen);
		await expect.element(screen.getByRole('region', FOUND_NAME)).toHaveAttribute('data-side', side);
		await userEvent.keyboard('{Escape}');
	}
});
