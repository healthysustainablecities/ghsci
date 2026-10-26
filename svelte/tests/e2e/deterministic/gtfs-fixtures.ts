// The public transport settings' answers, from the 2026-10-13 Milan research
// (the mockups' data): the city operator, two regional railways, an expired
// suburban operator and two national feeds.
import type { components } from '#lib/api/schema.js';

type Schemas = components['schemas'];

const candidate = (
	feed_id: string,
	operator: string,
	status: 'current' | 'expired' = 'current'
): Schemas['Candidate'] => ({
	provider: 'mobilitydatabase',
	feed_id,
	operator,
	name: null,
	place: 'Milan',
	official: true,
	status,
	score: 1,
	bbox: [7.6, 45.0, 7.7, 45.1],
	downloadable: true,
	license_url: null
});

export const GTFS_CANDIDATES = {
	area_bbox: [7.58, 44.98, 7.72, 45.12],
	feeds: [
		candidate('mdb-2666', 'Azienda Trasporti Milanesi (ATM)'),
		candidate('mdb-855', 'Trenord'),
		candidate('mdb-1319', 'Trenitalia'),
		candidate('tld-2236', 'STAV Vigevano', 'expired')
	],
	wide: [candidate('mdb-1077', 'OVapi (Netherlands)'), candidate('mdb-1139', 'Germany (DELFI)')],
	link_keys: true
} satisfies Schemas['GtfsCandidates'];

const stops = (count: number): Schemas['QuickCheck']['stops'] => ({
	type: 'FeatureCollection',
	features: Array.from({ length: count }, (_, i) => ({
		type: 'Feature',
		properties: {},
		geometry: {
			type: 'Point',
			coordinates: [7.61 + (i % 10) * 0.009, 45.01 + Math.floor(i / 10) * 0.009]
		}
	}))
});

const check = (
	modes: number[],
	inArea: number,
	start: string,
	end: string,
	crc: number,
	size: number
): Schemas['QuickCheck'] => ({
	version: `"${crc}"`,
	dataset_id: null,
	size_bytes: size,
	modes,
	service: { start, end },
	stops_in_area: inArea,
	stops: stops(Math.min(inArea, 60)),
	stops_crc: crc,
	feed_info: null
});

export const GTFS_CHECKS: Record<string, Schemas['QuickCheck']> = {
	'mdb-2666': check([0, 1, 3], 3235, '20260914', '20261019', 1, 36_385_000),
	'mdb-855': check([2, 3], 24, '20260726', '20261212', 2, 1_780_000),
	'mdb-1319': check([2], 4, '20260115', '20261212', 3, 6_400_000),
	'tld-2236': check([3], 25, '20250307', '20250331', 4, 1_680_000),
	'mdb-1077': check([3], 0, '20260901', '20261231', 5, 249_000_000),
	'mdb-1139': check([2, 3], 12, '20260901', '20261231', 6, 610_000_000)
};

const weekdays: Schemas['GtfsHours']['days'] = [
	'monday',
	'tuesday',
	'wednesday',
	'thursday',
	'friday'
];

export const GTFS_DAYS = {
	hours: { start: '07:00:00', end: '19:00:00', days: weekdays, is_default: true },
	default_hours: { start: '07:00:00', end: '19:00:00', days: weekdays, is_default: true },
	pick: {
		kind: 'week',
		shared: { representative_date: '20260914', date_range: ['20260914', '20260921'] },
		per_feed: null
	}
} satisfies Schemas['GtfsDays'];

export const GTFS_DOWNLOAD_READY = {
	state: 'ready',
	done_bytes: 36_385_000,
	total_bytes: 36_385_000,
	problem: null,
	feed: {
		sha256: 'a'.repeat(64),
		dataset_id: null,
		size_bytes: 36_385_000,
		retrieved_at: '2026-10-13T08:00:00+00:00',
		modes: [0, 1, 3],
		service: { start: '20260914', end: '20261019' },
		stops_in_area: 3235,
		stops: null,
		stops_crc: 1,
		feed_info: null,
		representative_date: '20260914',
		date_range: ['20260914', '20260921'],
		served_stops_in_area: 3190
	}
} satisfies Schemas['GtfsDownload'];
