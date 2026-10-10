import { describe, expect, it } from 'vitest';
import {
	defaultTimeWindow,
	representativeDateIsAnalysed,
	resolveServiceDays,
	timeWindowIsValid
} from './gtfs';

// This mirrors the BACKEND validator (`TimeOfDayWindow` + `TCQSMTimeWindow`). Every case
// below was run against the real Pydantic models; the verdicts must match exactly.
//
// A weaker check here is not cosmetic. It previously accepted all of the "rejected" rows,
// so readiness reported "Configured.", the feed badge stayed green — and Apply 422'd.
// That included the WRAPPED band (22:00 -> 06:00), i.e. the silent-null-headway bug the
// backend validator exists to reject, still fully reachable through the UI.
describe('timeWindowIsValid mirrors the backend', () => {
	it('accepts what the backend accepts', () => {
		expect(timeWindowIsValid(undefined)).toBe(true); // omitted -> backend default
		expect(timeWindowIsValid('weekday_am_peak')).toBe(true);
		expect(timeWindowIsValid('saturday_daytime')).toBe(true);
		expect(timeWindowIsValid({ start: '06:30:00', end: '20:00:00' })).toBe(true);
		// GTFS >24h notation: the ONLY correct way to cross midnight.
		expect(timeWindowIsValid({ start: '22:00:00', end: '30:00:00' })).toBe(true);
		expect(timeWindowIsValid({ start: '9:30:00', end: '19:00:00' })).toBe(true); // unpadded
	});

	const rejected: Array<[unknown, string]> = [
		[{ start: '22:00:00', end: '06:00:00' }, 'WRAPPED — gtfs-kit matches nothing'],
		[{ start: '07:00:00', end: '07:00:00' }, 'zero-width'],
		[{ start: '06:30', end: '19:00:00' }, 'HH:MM, not HH:MM:SS'],
		[{ start: '06:3', end: '19:00:00' }, 'mid-typing, committed on blur'],
		[{ start: '0730', end: '19:00:00' }, 'no colons'],
		[{ start: '07:00:00.5', end: '19:00:00' }, 'fractional seconds'],
		[{ start: '', end: '19:00:00' }, 'empty bound'],
		[{ start: '07:00:00' }, 'half-built band'],
		['weekday_brunch', 'not a TCQSM bucket'],
		['', 'empty name']
	];

	it.each(rejected)('rejects what the backend rejects: %j (%s)', (value: unknown) => {
		expect(timeWindowIsValid(value)).toBe(false);
	});
});

// D4: readiness mirrored only ONE of the backend's three GTFS rules, so the sidebar said
// "Configured." for configs Apply 422s on. These mirror `resolve_service_days` and the
// `representative_date` cross-field validator. The backend stays authoritative.
describe('service-day resolution mirrors the backend', () => {
	it('reads the day out of a day-scoped TCQSM bucket', () => {
		expect(resolveServiceDays('saturday_daytime', null)).toEqual(['saturday']);
		expect(resolveServiceDays('sunday_daytime', null)).toEqual(['sunday']);
		expect(resolveServiceDays('weekday_am_peak', null)).toContain('monday');
		expect(resolveServiceDays('weekday_am_peak', null)).not.toContain('saturday');
	});

	it('defaults an explicit band to weekdays, and lets service_days override', () => {
		const band = { start: '06:30:00', end: '20:00:00' };
		expect(resolveServiceDays(band, null)).toEqual([
			'monday',
			'tuesday',
			'wednesday',
			'thursday',
			'friday'
		]);
		expect(resolveServiceDays(band, ['sunday'])).toEqual(['sunday']);
	});

	it('rejects a representative_date the analysis does not cover', () => {
		// 2023-04-19 is a Wednesday; 2023-04-22 is a Saturday.
		expect(representativeDateIsAnalysed('20230419', 'weekday_am_peak', null)).toBe(true);
		expect(representativeDateIsAnalysed('20230419', 'saturday_daytime', null)).toBe(false);
		expect(representativeDateIsAnalysed('20230422', 'saturday_daytime', null)).toBe(true);
		expect(representativeDateIsAnalysed('20230422', 'weekday_am_peak', null)).toBe(false);
		// An explicit override wins, exactly as it does on the backend.
		expect(representativeDateIsAnalysed('20230419', 'saturday_daytime', ['wednesday'])).toBe(true);
	});
});

// Mirrors `MethodologyPolicy.gtfs_default_time_window`: legacy GHSCI measured 07:00-19:00,
// every other methodology keeps the weekday AM peak.
describe('defaultTimeWindow follows the methodology', () => {
	it('is legacy GHSCI twelve hours under legacy_v4_16, the project default', () => {
		expect(defaultTimeWindow('legacy_v4_16')).toEqual({ start: '07:00:00', end: '19:00:00' });
		expect(defaultTimeWindow(undefined)).toEqual({ start: '07:00:00', end: '19:00:00' });
	});

	it('is the weekday AM peak under the other methodologies', () => {
		expect(defaultTimeWindow('legacy_v0')).toBe('weekday_am_peak');
		expect(defaultTimeWindow('v1')).toBe('weekday_am_peak');
	});

	it('is a window the backend accepts, covering Monday to Friday', () => {
		for (const m of ['legacy_v4_16', 'legacy_v0', 'v1']) {
			const window = defaultTimeWindow(m);
			expect(timeWindowIsValid(window)).toBe(true);
			expect(resolveServiceDays(window, null)).not.toContain('saturday');
		}
	});
});
