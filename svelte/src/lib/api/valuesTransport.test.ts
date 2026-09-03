import { afterEach, describe, expect, it, vi } from 'vitest';
import {
	decodeFramed,
	decodeUuidList,
	fetchValueColumns,
	fetchValueSummary
} from './valuesTransport';

/** Build a framed body the way the server does: u32le header length + JSON + payload. */
function frame(header: object, payload: Uint8Array): ArrayBuffer {
	const hjson = new TextEncoder().encode(JSON.stringify(header));
	const out = new Uint8Array(4 + hjson.length + payload.length);
	new DataView(out.buffer).setUint32(0, hjson.length, true);
	out.set(hjson, 4);
	out.set(payload, 4 + hjson.length);
	return out.buffer;
}

describe('decodeFramed', () => {
	it('splits header JSON from the payload bytes', () => {
		const payload = Uint8Array.from([1, 2, 3]);
		const { header, payload: got } = decodeFramed(frame({ count: 3, grain: 'grid_cell' }, payload));
		expect(header).toEqual({ count: 3, grain: 'grid_cell' });
		expect(Array.from(got)).toEqual([1, 2, 3]);
	});

	it('round-trips float64 values through an aligned copy (the fetch path)', () => {
		const values = Float64Array.from([1.5, NaN, -0.25]);
		const { payload } = decodeFramed(frame({ n: 3 }, new Uint8Array(values.buffer.slice(0))));
		// The payload view is offset by 4 + header length — copy before viewing, as
		// fetchValueColumns does (Float64Array demands 8-byte alignment).
		const aligned = new Uint8Array(payload.length);
		aligned.set(payload);
		const decoded = new Float64Array(aligned.buffer);
		expect(decoded[0]).toBe(1.5);
		expect(Number.isNaN(decoded[1])).toBe(true);
		expect(decoded[2]).toBe(-0.25);
	});

	it('rejects truncated and malformed frames before reading outside the buffer', () => {
		expect(() => decodeFramed(new ArrayBuffer(3))).toThrow(/truncated frame prefix/);
		const truncated = new Uint8Array(8);
		new DataView(truncated.buffer).setUint32(0, 99, true);
		expect(() => decodeFramed(truncated.buffer)).toThrow(/truncated frame header/);
		expect(() => decodeFramed(frame([], new Uint8Array()))).toThrow(/must be an object/);
	});
});

describe('decodeUuidList', () => {
	it('formats 16-byte groups as canonical lowercase uuids', () => {
		const uuid = '00003cab-4110-5a2b-b1fd-0b92fdb4626c';
		const bytes = Uint8Array.from(
			uuid
				.replaceAll('-', '')
				.match(/../g)!
				.map((h) => parseInt(h, 16))
		);
		const two = new Uint8Array(32);
		two.set(bytes, 0);
		two.set(bytes, 16);
		expect(decodeUuidList(two)).toEqual([uuid, uuid]);
	});

	it('returns one string per 16 bytes', () => {
		expect(decodeUuidList(new Uint8Array(48))).toEqual([
			'00000000-0000-0000-0000-000000000000',
			'00000000-0000-0000-0000-000000000000',
			'00000000-0000-0000-0000-000000000000'
		]);
	});

	it('rejects a partial UUID instead of silently truncating it', () => {
		expect(() => decodeUuidList(new Uint8Array(17))).toThrow(/multiple of 16 bytes/);
	});
});

describe('fetchValueColumns id sidecar', () => {
	afterEach(() => vi.unstubAllGlobals());

	/** Stub `fetch` with the two framed bodies the transport can ask for, recording
	 *  every URL so the test can assert what was NOT requested. */
	function stubTransport(count: number) {
		const urls: string[] = [];
		const values = new Float64Array(Array.from({ length: count }, (_, i) => i));
		const idBytes = new Uint8Array(count * 16).map((_, i) => i % 256);
		vi.stubGlobal('fetch', (url: string) => {
			urls.push(url);
			const body = url.includes('feature-ids')
				? frame({ digest: 'd' }, idBytes)
				: frame(
						{
							result_set_id: 'rs',
							indicator_slug: 'm',
							grain: 'grid_cell',
							count,
							ids_digest: 'd',
							generation: 'g'
						},
						new Uint8Array(values.buffer)
					);
			return Promise.resolve({ ok: true, arrayBuffer: () => Promise.resolve(body) });
		});
		return urls;
	}

	it('skips the sidecar request entirely when the caller does not need ids', async () => {
		// THE point of the flag: on London that request is 365,175 x 16 B = 5.8 MB,
		// fetched only to join values onto features by id — which a baked metric
		// never does.
		const urls = stubTransport(3);
		const columns = await fetchValueColumns('p', 'rs', false);

		expect(columns.ids).toBeNull();
		expect(urls.filter((u) => u.includes('feature-ids'))).toEqual([]);
		expect(urls).toHaveLength(1);
		// The values themselves are unaffected — the map/chart still get every one.
		expect(Array.from(columns.values)).toEqual([0, 1, 2]);
		expect(columns.finiteCount).toBe(3);
	});

	it('still fetches the sidecar when the caller needs ids', async () => {
		const urls = stubTransport(3);
		const columns = await fetchValueColumns('p', 'rs', true);

		expect(columns.ids).toHaveLength(3);
		expect(urls.filter((u) => u.includes('feature-ids'))).toHaveLength(1);
	});

	it('validates the value count against the header, not against the ids', async () => {
		// Dropping the sidecar must not drop the integrity check with it.
		const urls = stubTransport(3);
		vi.stubGlobal('fetch', (url: string) => {
			urls.push(url);
			return Promise.resolve({
				ok: true,
				arrayBuffer: () =>
					Promise.resolve(
						frame(
							{
								result_set_id: 'rs-bad',
								indicator_slug: 'm',
								grain: 'grid_cell',
								count: 99,
								ids_digest: 'd',
								generation: 'g'
							},
							new Uint8Array(new Float64Array([1, 2, 3]).buffer)
						)
					)
			});
		});

		await expect(fetchValueColumns('p', 'rs-bad', false)).rejects.toThrow(
			/3 values against a declared count of 99/
		);
	});

	it('propagates cancellation to the network request', async () => {
		const signals: (AbortSignal | undefined)[] = [];
		vi.stubGlobal('fetch', (_url: string, init?: RequestInit) => {
			signals.push(init?.signal ?? undefined);
			return new Promise((_resolve, reject) => {
				init?.signal?.addEventListener('abort', () =>
					reject(new DOMException('Aborted', 'AbortError'))
				);
			});
		});
		const controller = new AbortController();
		const request = fetchValueColumns('p', 'cancelled', true, controller.signal);
		expect(signals).toEqual([controller.signal]);
		controller.abort();
		await expect(request).rejects.toMatchObject({ name: 'AbortError' });
	});
});

describe('fetchValueSummary', () => {
	afterEach(() => vi.unstubAllGlobals());

	it('decodes a bounded summary and forwards its display floor and signal', async () => {
		const controller = new AbortController();
		let requestUrl = '';
		let requestSignal: AbortSignal | null | undefined;
		vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
			requestUrl = url;
			requestSignal = init?.signal;
			return Promise.resolve({
				ok: true,
				json: () =>
					Promise.resolve({
						result_set_id: 'rs',
						indicator_slug: 'population_per_sqkm',
						grain: 'grid_cell',
						count: 1_000_000,
						finite_count: 900_000,
						percentiles: Array.from({ length: 101 }, (_, index) => index)
					})
			});
		});

		const summary = await fetchValueSummary('p', 'rs', 1, controller.signal);
		expect(requestUrl).toContain('format=summary');
		expect(requestUrl).toContain('minimum=1');
		expect(requestSignal).toBe(controller.signal);
		expect(summary.representation).toBe('summary');
		expect(summary.finiteCount).toBe(900_000);
		expect(summary.values).toHaveLength(101);
		expect(summary.values[0]).toBe(0);
		expect(summary.values[100]).toBe(100);
	});

	it('rejects a summary that is unbounded or not monotonic', async () => {
		vi.stubGlobal('fetch', () =>
			Promise.resolve({
				ok: true,
				json: () =>
					Promise.resolve({
						result_set_id: 'rs',
						count: 3,
						finite_count: 3,
						percentiles: Array.from({ length: 101 }, (_, index) => 100 - index)
					})
			})
		);
		await expect(fetchValueSummary('p', 'rs', null)).rejects.toThrow(/not monotonic/);
	});
});
