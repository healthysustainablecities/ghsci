import { describe, expect, it } from 'vitest';
import { decodeFramed, decodeUuidList } from './valuesTransport';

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
