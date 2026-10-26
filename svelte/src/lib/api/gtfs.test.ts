import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));
import {
	bandProblem,
	bandTime,
	copyForYear,
	coversYear,
	daysUntil,
	fetchCheck,
	formatPicked,
	gtfsDate,
	linkCitation,
	modeList,
	modesOf,
	outsideService,
	sameNetworks,
	storedLink,
	weekOf,
	windowDays,
	type Candidate,
	type Dataset,
	type QuickCheck
} from './gtfs';

// The links the server's rule is tested on too (tests/unit/test_gtfs_fetch.py).
const LINKS: {
	typed: string;
	browser: string | null;
	server: boolean;
	server_as_typed: boolean;
}[] = JSON.parse(
	readFileSync(new URL('../../../../tests/fixtures/gtfs_links.json', import.meta.url), 'utf-8')
).links;

const row = (feed_id: string, operator: string) => ({ feed_id, operator }) as Candidate;

function check(crc: number | null, stops: [number, number][]): QuickCheck {
	return {
		stops_crc: crc,
		stops: {
			type: 'FeatureCollection',
			features: stops.map((coordinates) => ({
				type: 'Feature',
				properties: {},
				geometry: { type: 'Point', coordinates }
			}))
		}
	} as unknown as QuickCheck;
}

describe('sameNetworks', () => {
	it('names the earlier row for two copies of one stops.txt', () => {
		const rows = [row('mdb-2783', 'Guaguas Municipales'), row('tld-767', 'City Council')];
		const checks = new Map([
			['mdb-2783', check(42, [[-15.41, 28.1]])],
			['tld-767', check(42, [[0, 0]])]
		]);
		expect(sameNetworks(rows, checks)).toEqual(new Map([['tld-767', 'Guaguas Municipales']]));
	});

	it('names a feed whose stops in the area are mostly another one’s', () => {
		const shared: [number, number][] = [
			[-9.1, 38.7],
			[-9.11, 38.71],
			[-9.12, 38.72],
			[-9.13, 38.73]
		];
		const rows = [row('carris', 'Carris Metropolitana'), row('tml', 'TML aggregate')];
		const checks = new Map([
			['carris', check(1, shared)],
			// 4 of 5 at the same 4-decimal places: 80 %.
			[
				'tml',
				check(2, [...shared.map(([x, y]) => [x + 0.00001, y] as [number, number]), [-9.5, 38.9]])
			]
		]);
		expect(sameNetworks(rows, checks).get('tml')).toBe('Carris Metropolitana');
	});

	it('leaves different networks, and rows not checked yet, alone', () => {
		const rows = [row('a', 'A'), row('b', 'B'), row('c', 'C')];
		const checks = new Map([
			[
				'a',
				check(1, [
					[1, 1],
					[2, 2]
				])
			],
			[
				'b',
				check(2, [
					[1, 1],
					[3, 3]
				])
			]
		]);
		expect(sameNetworks(rows, checks).size).toBe(0);
	});
});

describe('a pasted link', () => {
	it.each(LINKS.map((link) => [link.typed.slice(0, 48), link] as const))(
		'is stored as the browser reads it, when the server takes that: %j',
		(_, link) => {
			let reading: string | null = null;
			try {
				reading = new URL(link.typed).href;
			} catch {
				// The browser refuses it.
			}
			expect(reading).toBe(link.browser);
			expect(storedLink(link.typed)).toBe(link.server ? link.browser : null);
		}
	);

	it('is cited without its query', () => {
		expect(linkCitation('https://opendata.example/gtfs.zip?api_key=s3cret')).toBe(
			'https://opendata.example/gtfs.zip'
		);
	});
});

describe('modes', () => {
	it('names each mode once, metro first, extended codes by their hundred', () => {
		expect(modesOf([3, 0, 1, 3])).toEqual(['metro', 'tram', 'bus']);
		expect(modesOf([109, 700, 1000, 1300, 42])).toEqual(['rail', 'bus', 'ferry', 'cable', 'other']);
		expect(modeList([3, 0, 1])).toBe('Metro, tram, bus');
		expect(modeList([2, 3])).toBe('Rail, bus');
	});

	it('reads suburban railway as rail, metro and underground as metro, the monorail as 12', () => {
		expect(modesOf([300])).toEqual(['rail']);
		expect(modesOf([500, 600])).toEqual(['metro']);
		expect(modesOf([405])).toEqual(modesOf([12]));
		expect(modesOf([401, 405])).toEqual(['metro', 'rail']);
		expect(modesOf([1100, 1600])).toEqual(['other']);
	});
});

describe('dates', () => {
	it('reads a GTFS date as a local calendar day', () => {
		const d = gtfsDate('20261019');
		expect([d.getFullYear(), d.getMonth(), d.getDate()]).toEqual([2026, 9, 19]);
	});

	it('reads a band as the backend does: HH:MM:SS, the end after the start', () => {
		expect(bandTime('7:30:00')).toBe('07:30:00');
		expect(bandTime('25:00:00')).toBe('25:00:00');
		expect(bandTime('7:00')).toBeNull();
		expect(bandTime('07:60:00')).toBeNull();
		expect(bandProblem('07:00:00', '10:00:00')).toBeNull();
		expect(bandProblem('22:00:00', '30:00:00')).toBeNull();
		expect(bandProblem('22:00:00', '06:00:00')).toBe('order');
		expect(bandProblem('07:00:00', '07:00:00')).toBe('order');
		expect(bandProblem('7h', '10:00:00')).toBe('time');
		expect(windowDays('saturday_daytime')).toEqual(['saturday']);
		expect(windowDays({ start: '07:00:00', end: '10:00:00' })).toHaveLength(5);
	});

	it('says when a measured week runs past its timetable', () => {
		const week = ['20260914', '20260921'];
		const service = (start: string, end: string) => ({ service: { start, end }, date_range: week });
		expect(outsideService(service('20260101', '20261231'))).toBe(false);
		expect(outsideService(service('20260101', '20260920'))).toBe(false); // Sunday the 20th is last
		expect(outsideService(service('20260101', '20260916'))).toBe(true);
		expect(outsideService(service('20260915', '20261231'))).toBe(true);
		expect(outsideService({ service: null, date_range: week })).toBe(false);
	});

	it('counts the days left to the end of a timetable', () => {
		const today = new Date(2026, 9, 13, 18, 30);
		expect(daysUntil('20261019', today)).toBe(6);
		expect(daysUntil('20261013', today)).toBe(0);
		expect(daysUntil('20250331', today)).toBeLessThan(0);
	});

	it('shows a picked week as its analysed days, the range end being exclusive', () => {
		const weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
		const week = { representative_date: '20260914', date_range: ['20260914', '20260921'] };
		expect(formatPicked(week, weekdays)).toBe(
			new Intl.DateTimeFormat('en', {
				day: 'numeric',
				month: 'short',
				year: 'numeric'
			}).formatRange(new Date(2026, 8, 14), new Date(2026, 8, 18))
		);
		// The representative date may be any analysed day: the range is still in order.
		const friday = { representative_date: '20260918', date_range: ['20260914', '20260921'] };
		expect(formatPicked(friday, weekdays)).toBe(formatPicked(week, weekdays));
		const saturday = { representative_date: '20260919', date_range: ['20260914', '20260921'] };
		expect(formatPicked(saturday, ['saturday'])).toBe(
			new Date(2026, 8, 19).toLocaleDateString('en', {
				day: 'numeric',
				month: 'short',
				year: 'numeric'
			})
		);
	});
});

describe('weekOf', () => {
	it('is the Monday-start week of the day, its first analysed day representative', () => {
		const weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
		expect(weekOf('20260917', weekdays)).toEqual({
			representative_date: '20260914',
			date_range: ['20260914', '20260921']
		});
		expect(weekOf('20260920', ['saturday'])).toEqual({
			representative_date: '20260919',
			date_range: ['20260914', '20260921']
		});
		// Across a month and a year.
		expect(weekOf('20270101', weekdays).date_range).toEqual(['20261228', '20270104']);
	});
});

describe('fetchCheck', () => {
	it('keeps at most four checks in flight, as the server allows', async () => {
		const pending: (() => void)[] = [];
		get.mockImplementation(
			() =>
				new Promise((resolve) =>
					pending.push(() => resolve({ data: { size_bytes: 1 }, error: undefined }))
				)
		);
		const all = Array.from({ length: 6 }, (_, i) => fetchCheck('p', `mdb-${i}`));
		await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(4));
		pending.shift()?.();
		await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(5));
		while (pending.length) pending.shift()?.();
		await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(6));
		pending.shift()?.();
		await Promise.all(all);
	});
});

describe('earlier copies', () => {
	const copy = (id: string, start: string, end: string) =>
		({ id, service_start: start, service_end: end }) as Dataset;

	it('tells whether a copy runs at all in a year', () => {
		expect(coversYear({ start: '20260914', end: '20261019' }, 2026)).toBe(true);
		expect(coversYear({ start: '20260914', end: '20261019' }, 2025)).toBe(false);
		expect(coversYear({ start: '20251201', end: '20260131' }, 2025)).toBe(true);
		expect(coversYear(null, 2026)).toBe(false);
	});

	it('picks the copy that runs most in the year, the newest on a tie', () => {
		const copies = [
			copy('mdb-1-202409010000', '20240901', '20250630'),
			copy('mdb-1-202305010000', '20230417', '20230618'),
			copy('mdb-1-202301050000', '20230105', '20230620'),
			copy('mdb-1-202201010000', '20220101', '20220201')
		];
		expect(copyForYear(copies, 2023)?.id).toBe('mdb-1-202301050000');
		expect(copyForYear(copies, 2025)?.id).toBe('mdb-1-202409010000');
		expect(copyForYear(copies, 2019)).toBeNull();
		const twins = [copy('newer', '20230101', '20231231'), copy('older', '20230101', '20231231')];
		expect(copyForYear(twins, 2023)?.id).toBe('newer');
	});
});
