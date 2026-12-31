// One address-lookup answer (`POST …/address-lookup`), for the home suites.
import type { AddressLookupResponse } from '#lib/api/addressLookup.js';

export const FOUND: AddressLookupResponse = {
	status: 'ok',
	label: 'Calle Mayor de Triana 50',
	lon: 7.02,
	lat: 45.05,
	snap_m: 14.2,
	rows: [
		{ key: 'fresh_food_market', distance_m: 230.4, horizon_m: 2000 },
		{ key: 'convenience', distance_m: 184, horizon_m: 2000 },
		{ key: 'pt_any', distance_m: 155, horizon_m: 2000 },
		{ key: 'pt_gtfs_freq_20', distance_m: 165, horizon_m: 2000 },
		{ key: 'public_open_space_any', distance_m: 38, horizon_m: 2000 },
		{ key: 'public_open_space_large', distance_m: null, horizon_m: 2000 },
		{ key: 'large_public_green_space', distance_m: 889, horizon_m: 2000 },
		{ key: 'restaurant', distance_m: 96, horizon_m: 2000 },
		{ key: 'cafe', distance_m: 72, horizon_m: 2000 },
		{ key: 'bar', distance_m: 310, horizon_m: 2000 }
	]
};
