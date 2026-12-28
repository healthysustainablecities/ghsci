import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const { put, get } = vi.hoisted(() => ({ put: vi.fn(), get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { PUT: put, GET: get, POST: vi.fn() } }));

import { flushSync } from 'svelte';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';
import { ProjectStore } from './project.svelte';
import { SAVE_DEBOUNCE_MS } from './project/defaults';

// Settings a person made are never lost or replaced without their word.

const tagged = (tag: string) => ({
	status: 200,
	headers: new Headers({ ETag: `"${tag}"` })
});
const SETTINGS = { name: 'Turin', codename: 'turin', target_year: 2026 };
const OTHER = { name: 'Milan', codename: 'milan' };
const refused = (status: number, body: object = { detail: 'no' }) => ({
	error: body,
	response: { status }
});

let store: ProjectStore;
const sent = () => put.mock.calls.map(([, { body }]) => body.name);

/** Edit the name as a field does. */
function type(name: string) {
	store.config.name = name;
	flushSync();
}
const wait = (ms = SAVE_DEBOUNCE_MS + 100) => vi.advanceTimersByTimeAsync(ms);

async function openTurin() {
	get.mockResolvedValue({ data: SETTINGS, response: tagged('v1') });
	expect((await store.open('turin')).ok).toBe(true);
	flushSync();
}

beforeEach(() => {
	localStorage.clear();
	put.mockReset().mockResolvedValue({ data: {}, response: tagged('v2') });
	get.mockReset();
	vi.useFakeTimers();
	store = new ProjectStore();
});
afterEach(() => {
	store.close();
	vi.useRealTimers();
});

// --- A load that fails -----------------------------------------------------------

it.each([
	['an error', () => Promise.resolve(refused(503))],
	['no answer', () => Promise.reject(new TypeError('Failed to fetch'))]
])(
	'a resume that gets %s opens nothing, so no edit can replace the settings',
	async (_, answer) => {
		localStorage.setItem('ghsci_current_project_id', 'turin');
		localStorage.setItem(
			'ghsci_current_project',
			JSON.stringify({ ...SETTINGS, name: 'Old copy' })
		);
		get.mockImplementation(answer);
		store.resumeIfAuthenticated();
		await wait(0);

		expect(store.resuming).toBe(false);
		expect(store.id).toBe('');
		// The next visit still knows where the reader was.
		expect(localStorage.getItem('ghsci_current_project_id')).toBe('turin');
		type('Edited');
		await wait();
		expect(put).not.toHaveBeenCalled();
	}
);

it('no answer while opening another project is a failure, and leaves this one alone', async () => {
	await openTurin();
	get.mockRejectedValue(new TypeError('Failed to fetch'));
	expect((await store.open('milan')).ok).toBe(false);
	expect(store.id).toBe('turin');
});

it('a project whose last run cannot be read is not started again from blank settings', async () => {
	await openTurin();
	get.mockImplementation((path: string) =>
		Promise.resolve(refused(path.endsWith('/draft') ? 404 : 503))
	);
	expect((await store.open('milan', OTHER)).ok).toBe(false);
	expect(put).not.toHaveBeenCalled();
	expect(store.id).toBe('turin');
});

// --- An edit undone --------------------------------------------------------------

it('an edit undone before it is sent is not sent', async () => {
	await openTurin();
	type('Milan');
	type('Turin');
	expect(store.syncStatus).toBe('synced');
	await wait();
	expect(put).not.toHaveBeenCalled();
	expect(await store.saved()).toBe(true);
});

it('an edit undone while it is being sent is sent undone', async () => {
	await openTurin();
	let answer: (value: unknown) => void = () => {};
	put.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
	type('Milan');
	await wait();
	type('Turin');
	answer({ data: {}, response: tagged('v2') });
	await wait();
	expect(sent()).toEqual(['Milan', 'Turin']);
	expect(store.syncStatus).toBe('synced');
});

// --- A save that is refused ------------------------------------------------------

const INVALID = refused(400, {
	detail: 'x',
	context: { errors: [{ loc: ['body', 'name'], msg: 'is empty' }] }
});

it('a refused save says why, and undoing the edit clears it', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	await openTurin();
	put.mockResolvedValue(INVALID);
	type(' ');
	await wait();
	expect(store.failure).toEqual({ outdated: false, reason: 'name: is empty' });
	type('Turin');
	expect(store.failure).toBeNull();
	expect(store.syncStatus).toBe('synced');
});

it('settings that cannot be saved keep their project open until they are given up', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	await openTurin();
	put.mockResolvedValue(INVALID);
	type(' ');

	get.mockResolvedValue({ data: OTHER, response: tagged('m1') });
	expect(await store.open('milan')).toMatchObject({ ok: false, unsaved: true });
	expect(await store.leave()).toBe(false);
	expect((await store.create('Rome')).ok).toBe(false);
	expect(store.id).toBe('turin');
	expect(store.config.name).toBe(' ');

	get.mockResolvedValueOnce({ data: SETTINGS, response: tagged('v1') });
	expect(await store.reload()).toBe(true);
	expect(store.config.name).toBe('Turin');
	expect((await store.open('milan')).ok).toBe(true);
	expect(store.config.name).toBe('Milan');
});

it('settings of a project deleted elsewhere hold nobody back', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	await openTurin();
	put.mockResolvedValue(refused(404));
	type('Milan');
	await wait();
	expect(await store.saved()).toBe(false);
	expect(await store.leave()).toBe(true);
	expect(store.id).toBe('');
});

it('the browser asks before a page with unsaved settings is closed', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const closing = () => {
		const event = new Event('beforeunload', { cancelable: true });
		window.dispatchEvent(event);
		return event.defaultPrevented;
	};
	await openTurin();
	expect(closing()).toBe(false);
	put.mockResolvedValue(INVALID);
	type(' ');
	await wait();
	expect(closing()).toBe(true);
});

// --- Two tabs --------------------------------------------------------------------

it('every save names the version it was made on', async () => {
	await openTurin();
	type('A');
	await wait();
	type('B');
	await wait();
	expect(put.mock.calls.map(([, { params }]) => params.header)).toEqual([
		{ 'if-match': '"v1"' },
		{ 'if-match': '"v2"' }
	]);
});

it('settings changed in another tab are not replaced, and can be loaded', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	await openTurin();
	put.mockResolvedValue(refused(412, { detail: 'x', code: 'draft_changed' }));
	type('Mine');
	await wait(60_000);
	expect(put).toHaveBeenCalledTimes(1);
	expect(store.failure?.outdated).toBe(true);
	// Undone, the page still shows old settings: a run must not start from them.
	type('Turin');
	expect(store.failure?.outdated).toBe(true);
	expect(await store.saved()).toBe(false);

	get.mockResolvedValue({ data: { ...SETTINGS, name: 'Theirs' }, response: tagged('v9') });
	const before = store.loads;
	await store.reload();
	expect(store.config.name).toBe('Theirs');
	expect(store.failure).toBeNull();
	expect(store.loads).toBe(before + 1);
	put.mockResolvedValue({ data: {}, response: tagged('v10') });
	type('Mine');
	await wait();
	expect(put.mock.lastCall![1].params.header).toEqual({ 'if-match': '"v9"' });
	expect(store.syncStatus).toBe('synced');
});

it('settings changed in another tab can be replaced by these, when a person says so', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	await openTurin();
	put.mockResolvedValueOnce(refused(412, { detail: 'x', code: 'draft_changed' }));
	type('Mine');
	await wait();
	expect(store.failure?.outdated).toBe(true);
	await store.keepMine();
	expect(put.mock.lastCall![1].params.header).toBeUndefined();
	expect(sent()).toEqual(['Mine', 'Mine']);
	expect(store.failure).toBeNull();
	expect(store.syncStatus).toBe('synced');
});

/** The server's own rule: a save of another version is refused, but for the document it
 *  already holds. */
function server() {
	const held = { ...SETTINGS, version: 1 } as Record<string, unknown> & { version: number };
	const tag = () => tagged(`s${held.version}`);
	const same = (body: object) =>
		Object.entries(body).every(([k, v]) => k === 'version' || !(k in SETTINGS) || held[k] === v);
	const take = (body: object) => Object.assign(held, body, { version: held.version + 1 });
	put.mockImplementation(async (_, { body, params }) => {
		const match = params.header?.['if-match'];
		if (match && match !== `"s${held.version}"` && !same(body))
			return refused(412, { detail: 'changed', code: 'draft_changed' });
		if (!same(body)) take(body);
		return { data: {}, response: tag() };
	});
	get.mockImplementation(async () => ({ data: { ...held }, response: tag() }));
	return { held, take };
}

/** Let the next save wait for `answer`. */
function holdSave() {
	let answer: (value: unknown) => void = () => {};
	put.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
	return (value: unknown) => answer(value);
}

it.each(['Turin', 'Milano'])(
	'a save that arrived without an answer is no conflict with the next one (%s)',
	async (next) => {
		expectConsoleOutput(/Failed to autosave draft/);
		const { held, take } = server();
		await store.open('turin');
		put.mockImplementationOnce(async (_, { body }) => {
			take(body);
			throw new TypeError('Failed to fetch');
		});
		type('Milan');
		await wait();
		type(next);
		await wait();
		expect(store.failure).toBeNull();
		expect(store.syncStatus).toBe('synced');
		expect(held.name).toBe(next);
	}
);

it('a correction typed while the refused save is on its way is sent', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const { held } = server();
	await store.open('turin');
	const answer = holdSave();
	type('');
	await wait();
	type('Milan');
	await wait();
	answer(INVALID);
	await wait(0);
	expect(held.name).toBe('Milan');
	expect(store.failure).toBeNull();
	expect(store.syncStatus).toBe('synced');
});

it('giving up while a save is on its way shows what the server holds in the end', async () => {
	const { held, take } = server();
	await store.open('turin');
	const answer = holdSave();
	type('Milan');
	await wait();
	const given = store.reload();
	take({ name: 'Milan' });
	answer({ data: {}, response: tagged(`s${held.version}`) });
	expect(await given).toBe(true);
	expect(store.config.name).toBe(held.name);
	expect(store.syncStatus).toBe('synced');
});

it('settings kept over others and refused are not taken for saved', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const { take } = server();
	await store.open('turin');
	take({ name: 'Theirs' });
	type('Mine');
	await wait();
	expect(store.failure?.outdated).toBe(true);
	put.mockResolvedValueOnce(INVALID);
	await store.keepMine();
	expect(store.syncStatus).toBe('error');
	expect(await store.reload()).toBe(true);
	expect(store.config.name).toBe('Theirs');
});

it('what an editor holds back is not written over the settings loaded in its place', async () => {
	const { held, take } = server();
	await store.open('turin');
	let typed: string | null = 'Held';
	const commit = () => {
		if (typed) store.config.name = typed;
		typed = null;
	};
	const forget = store.holdBack(commit);
	take({ name: 'Theirs' });
	await store.reload();
	forget();
	commit(); // As the editor does when it closes.
	await wait();
	expect(store.config.name).toBe('Theirs');
	expect(held.name).toBe('Theirs');
});

it('a window that gets the focus shows what was saved elsewhere', async () => {
	const { take } = server();
	await store.open('turin');
	take({ name: 'Theirs' });
	window.dispatchEvent(new Event('focus'));
	await wait(0);
	expect(store.config.name).toBe('Theirs');
});

it('a tab the reader comes back to shows what was saved elsewhere, but keeps an edit', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const { held, take } = server();
	await store.open('turin');
	const back = async () => {
		document.dispatchEvent(new Event('visibilitychange'));
		await wait(0);
	};
	const before = store.loads;
	await back(); // Nothing changed: the page is left as it is.
	expect(store.loads).toBe(before);

	take({ name: 'Theirs' });
	await back();
	expect(store.config.name).toBe('Theirs');
	expect(store.loads).toBe(before + 1);

	take({ name: 'Theirs again' });
	type('Mine');
	await back();
	expect(store.config.name).toBe('Mine');
	expect(store.failure?.outdated).toBe(true);
	expect(held.name).toBe('Theirs again');
});

it('an edit still waiting to be sent is given up too', async () => {
	const { held } = server();
	await store.open('turin');
	type('Milan');
	let answer: (value: unknown) => void = () => {};
	get.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
	const given = store.reload();
	await wait(); // The debounce would have ended by now.
	answer({ data: { ...held }, response: tagged('s1') });
	expect(await given).toBe(true);
	expect(store.config.name).toBe('Turin');
	expect(put).not.toHaveBeenCalled();
});

it('an edit that could not be given up is still saved', async () => {
	const { held } = server();
	await store.open('turin');
	type('Milan');
	get.mockRejectedValueOnce(new TypeError('Failed to fetch'));
	expect(await store.reload()).toBe(false);
	await wait(3000);
	expect(held.name).toBe('Milan');
});

it('a document the server fails on does not hold up its correction', async () => {
	expectConsoleOutput(/Failed to autosave draft/);
	const { held } = server();
	await store.open('turin');
	put.mockResolvedValueOnce(refused(500));
	type('Bad');
	await wait();
	type('Good');
	await wait();
	expect(sent()).toEqual(['Bad', 'Good']);
	expect(held.name).toBe('Good');
});
