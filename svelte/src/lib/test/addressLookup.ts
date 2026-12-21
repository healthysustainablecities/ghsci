// One address-lookup answer (`POST …/address-lookup`), for the home suites.
import type { AddressLookupResponse } from '#lib/api/addressLookup.js';

export const FOUND: AddressLookupResponse = {
	status: 'ok',
	label: 'Calle Mayor de Triana 50',
	lon: 7.02,
	lat: 45.05,
	snap_m: 14.2,
	rows: [
		{ key: 'fresh_food_market', distance_m: 230.4 },
		{ key: 'convenience', distance_m: 184 },
		{ key: 'pt_any', distance_m: 155 },
		{ key: 'pt_gtfs_freq_20', distance_m: 165 },
		{ key: 'public_open_space_any', distance_m: 38 },
		{ key: 'large_public_green_space', distance_m: 889 }
	],
	longest_daily_m: 230.4
};
