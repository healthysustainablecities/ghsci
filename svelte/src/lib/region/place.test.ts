import { beforeEach, describe, expect, it, vi } from 'vitest';

const { resolvePlace } = vi.hoisted(() => ({ resolvePlace: vi.fn() }));
vi.mock('#lib/api/queries.js', () => ({ resolvePlace }));

import { pinPlace, placeRegion } from './place';

const PARMA = {
	display_name: 'Parma, Emilia-Romagna, Italia',
	osm_type: 'relation',
	osm_id: 43452,
	country_code: 'it',
	place_type: 'city',
	area_sqkm: 261
};

beforeEach(() => {
	resolvePlace.mockReset().mockResolvedValue({
		osm_type: 'relation',
		osm_id: 43452,
		region: { country_code: 'it', buffer_m: 1600 }
	});
});

describe('placeRegion', () => {
	it('is the pick as a place region, and nothing else', () => {
		expect(placeRegion(PARMA, 1600)).toEqual({
			kind: 'place',
			query: 'Parma, Emilia-Romagna, Italia',
			country_code: 'it',
			osm_type: 'relation',
			osm_id: 43452,
			buffer_m: 1600
		});
	});
});

describe('pinPlace', () => {
	it('pins the region to the resolved boundary and names its country', async () => {
		const pinned = await pinPlace(placeRegion(PARMA, 1600));

		expect(pinned.countryCode).toBe('IT');
		expect(pinned.region).toEqual({
			kind: 'place',
			query: 'Parma, Emilia-Romagna, Italia',
			country_code: 'IT',
			osm_type: 'relation',
			osm_id: 43452,
			buffer_m: 1600
		});
	});

	it('refuses a boundary other than the one picked', async () => {
		resolvePlace.mockResolvedValue({ osm_type: 'relation', osm_id: 1, region: {} });

		await expect(pinPlace(placeRegion(PARMA, 1600))).rejects.toThrow();
	});
});
