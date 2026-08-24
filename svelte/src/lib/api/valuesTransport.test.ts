import { afterEach, describe, expect, it, vi } from 'vitest';
import { decodeFramed, decodeUuidList, fetchValueColumns } from './valuesTransport';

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
		const columns = await fetchValueColumns('p', 'rs-with-ids', true);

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
								result_set_id: 'rs',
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
});
