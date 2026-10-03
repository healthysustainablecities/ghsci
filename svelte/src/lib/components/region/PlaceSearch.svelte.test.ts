import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { POST: post, PUT: vi.fn(), GET: vi.fn() }
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import PlaceSearch from './PlaceSearch.svelte';

const CANDIDATE = {
	display_name: 'Las Palmas de Gran Canaria, Canarias, España',
	osm_type: 'relation',
	osm_id: 6543210,
	country_code: 'ES',
	place_type: 'administrative',
	area_sqkm: 63
};

function answer(candidates: Record<string, unknown>[], filteredOut = 0) {
	return { data: { candidates, filtered_out: filteredOut }, error: undefined };
}

/** The VISIBLE empty line. `Command.Empty` and the polite live region carry the
 *  same sentence, so a plain text match resolves to both. */
function emptyLine(): string {
	return document.querySelector('[data-slot="command-empty"]')?.textContent ?? '';
}

async function mount(props: Record<string, unknown> = {}) {
	return await render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: PlaceSearch as never,
			props: { onselect: vi.fn(), ...props }
		}
	});
}

beforeEach(() => {
	post.mockReset();
});

test('a result with no areal match says so, and says it differently from no match', async () => {
	// Two states, because they call for different advice: "nothing is called that"
	// versus "things are, but none of them is a boundary you can analyse".
	post.mockResolvedValue(answer([], 3));
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('main street');

	// Shown AND announced — two elements carry the sentence, so each is asserted
	// where it lives rather than by a text match that finds both.
	await expect
		.element(screen.getByRole('status'))
		.toMatchTextContent(/none of them has a boundary/i);
	expect(emptyLine()).toMatch(/none of them has a boundary/i);
	expect(document.body.textContent).not.toMatch(/no places match/i);
});

test('no match at all says no match', async () => {
	post.mockResolvedValue(answer([], 0));
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('zzzzzzz');

	await expect.element(screen.getByRole('status')).toMatchTextContent(/no places match/i);
	expect(emptyLine()).toMatch(/no places match/i);
});

test('a geocoder outage is a retryable outage, not "no places match"', async () => {
	// Before the search endpoint existed these were the same 400, which is why an
	// outage used to read as "no such place" — the exact defect this separates.
	post.mockResolvedValue({
		data: undefined,
		error: { code: 'geocoder_unavailable', title: 'Place search is temporarily unavailable' },
		response: { status: 503 }
	});
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');

	await expect.element(screen.getByText(/temporarily unavailable/i)).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /search again/i })).toBeInTheDocument();
	// `Command.Empty` keys off "no options mounted", which is equally true here.
	expect(document.body.textContent).not.toMatch(/no places match/i);
});

test('nothing is declared empty while the search is still in flight', async () => {
	let release: (value: unknown) => void = () => {};
	const held = new Promise((resolve) => (release = resolve));
	post.mockReturnValue(held.then(() => answer([CANDIDATE])));
	const screen = await mount();

	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await expect.element(screen.getByText(/searching/i)).toBeInTheDocument();
	// Mid-request there is no verdict to state.
	expect(document.body.textContent).not.toMatch(/no places match/i);

	release(null);
	await expect.element(screen.getByText('Las Palmas de Gran Canaria')).toBeInTheDocument();
});

test('the name already applied is displayed, not searched for', async () => {
	// The page puts the applied name in the field on mount, after an apply and
	// after a Restore. Searching for it would spend a trip through a process-wide
	// 1 req/s upstream to be told what the project already holds.
	post.mockResolvedValue(answer([CANDIDATE]));
	await mount({ value: CANDIDATE.display_name, applied: CANDIDATE.display_name });

	await new Promise((r) => setTimeout(r, 600));
	expect(post).not.toHaveBeenCalled();
});

test('the field names itself, so anything that sends focus here has a target', async () => {
	// The "Re-select the place" action focuses this id, and `<Label for>` names it.
	// While it resolved to nothing, both were inert and neither said so.
	post.mockResolvedValue(answer([]));
	const screen = await mount({ id: 'region-search' });

	await expect
		.element(screen.getByPlaceholder(/search for a city/i))
		.toHaveAttribute('id', 'region-search');
});

test('the result announcement changes between searches, so each one is spoken', async () => {
	// `aria-live` fires on a text CHANGE. A constant "Results updated" is announced
	// once per page visit and never again — including for the search the user is
	// actually waiting on.
	post.mockImplementation((_path: string, init?: { body?: Record<string, unknown> }) =>
		Promise.resolve(
			String(init?.body?.query ?? '').includes('turin')
				? answer([{ ...CANDIDATE, display_name: 'Torino, Piemonte, Italia', osm_id: 1 }])
				: answer([CANDIDATE])
		)
	);
	const screen = await mount();
	const field = screen.getByPlaceholder(/search for a city/i);

	await field.fill('las palmas');
	await expect
		.element(screen.getByRole('status'))
		.toMatchTextContent(/one place found for las palmas/i);

	await field.fill('turin');
	await expect.element(screen.getByRole('status')).toMatchTextContent(/one place found for turin/i);
});
