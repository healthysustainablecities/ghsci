import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const { applyAuthStatus } = vi.hoisted(() => ({ applyAuthStatus: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ applyAuthStatus }));

import { uploadFile } from './uploads.js';

class Request {
	static last: Request;
	upload: { onprogress?: (event: unknown) => void } = {};
	headers: Record<string, string> = {};
	status = 0;
	response: unknown = null;
	onload?: () => void;
	onabort?: () => void;
	constructor() {
		Request.last = this;
	}
	open = vi.fn();
	send = vi.fn();
	setRequestHeader = (name: string, value: string) => (this.headers[name] = value);
	abort = () => this.onabort?.();
	answer(status: number, response: unknown) {
		Object.assign(this, { status, response });
		this.onload?.();
	}
}

beforeEach(() => vi.stubGlobal('XMLHttpRequest', Request));
afterEach(() => vi.unstubAllGlobals());

const file = new File(['x'], 'a.zip');

test('says how much has left, and the answer in the reader’s language', async () => {
	const onprogress = vi.fn();
	const sent = uploadFile(file, 'gtfs_zip', { onprogress });
	Request.last.upload.onprogress?.({ loaded: 1, total: 4 });
	expect(onprogress).toHaveBeenCalledWith(0.25);
	expect(Request.last.headers['Accept-Language']).toBe('en');
	Request.last.answer(200, { path: 'p' });
	await expect(sent).resolves.toEqual({ path: 'p' });
});

test('a refusal carries the server’s reason', async () => {
	const sent = uploadFile(file, 'gtfs_zip');
	Request.last.answer(413, { detail: 'Too big.' });
	await expect(sent).rejects.toThrow('Too big.');
});

test('a lost session goes to sign-in, as in every other request', async () => {
	const sent = uploadFile(file, 'gtfs_zip');
	Request.last.answer(401, null);
	await expect(sent).rejects.toThrow();
	expect(applyAuthStatus).toHaveBeenLastCalledWith(401, '/api/v1/uploads?kind=gtfs_zip');
});

test('stops when told to', async () => {
	const stop = new AbortController();
	const sent = uploadFile(file, 'gtfs_zip', { signal: stop.signal });
	stop.abort();
	await expect(sent).rejects.toMatchObject({ name: 'AbortError' });
});
