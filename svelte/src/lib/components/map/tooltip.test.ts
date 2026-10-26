import { describe, expect, it } from 'vitest';
import {
	fieldRow,
	fmt,
	getPath,
	tooltipRows,
	tooltipTitle,
	type TooltipDescriptor
} from './tooltip';

describe('getPath', () => {
	it('resolves a top-level key', () => {
		expect(getPath({ name: 'Café' }, 'name')).toBe('Café');
	});
	it('resolves a dotted path into a nested object', () => {
		expect(getPath({ addr: { full: '12 Main St' } }, 'addr.full')).toBe('12 Main St');
	});
	it('parses a nested object handed back as a JSON string (tile round-trip)', () => {
		expect(getPath({ addr: '{"full":"9 Oak"}' }, 'addr.full')).toBe('9 Oak');
	});
	it('returns undefined for a missing path', () => {
		expect(getPath({ a: 1 }, 'b.c')).toBeUndefined();
		expect(getPath({}, 'x')).toBeUndefined();
	});
});

describe('fmt', () => {
	it('formats minutes and hectares', () => {
		expect(fmt.minutes(7.6)).toBe('8 min');
		expect(fmt.ha(1.234)).toBe('1.2 ha');
	});
	it('count rounds a (possibly fractional) value with locale grouping', () => {
		expect(fmt.count(12345.6)).toBe((12346).toLocaleString());
		expect(fmt.count(999)).toBe((999).toLocaleString());
	});
	it('maps coded values, passing unknown codes through', () => {
		const m = fmt.map({ OA: 'Public', RA: 'Restricted' });
		expect(m('OA')).toBe('Public');
		expect(m('ZZ')).toBe('ZZ');
	});

	// The transit-stop frequency label. It is derived HERE from `headway_min` because a
	// cutoff is a view of the headway, not a fact about the stop — the loader used to bake
	// a `passes_threshold` boolean into the DB against a configured `threshold_class`, a
	// knob that drove no indicator. The bands are the two the app actually publishes
	// (≤20 min and ≤30 min), matching the `sp_distance_pt_stop_headway_le_{20,30}_m` gates.
	it('classifies a headway against the two published frequency thresholds', () => {
		expect(fmt.headwayClass(8)).toBe('Frequent (≤20 min)');
		expect(fmt.headwayClass(20)).toBe('Frequent (≤20 min)'); // inclusive, like the gate
		expect(fmt.headwayClass(20.1)).toBe('≤30 min');
		expect(fmt.headwayClass(30)).toBe('≤30 min'); // inclusive
		expect(fmt.headwayClass(45)).toBe('Infrequent (>30 min)');
	});

	it('renders no frequency label when the headway is unmeasurable', () => {
		// A stop with zero in-window trips carries headway_min=null. It must NOT read as
		// frequent: an "infinite" headway is the worst case, not the best. An empty string
		// makes `fieldRow` drop the row entirely.
		expect(fmt.headwayClass(null)).toBe('');
		expect(fmt.headwayClass(undefined)).toBe('');
		expect(fmt.headwayClass('n/a')).toBe('');
	});

	// Under a methodology with a coverage gate (v1: 0.8), the frequent-service indicators
	// count a stop only when its share of the analysed days with in-window service
	// reaches the gate; the label states the same (review of 2026-10-15, item o).
	it('under a coverage gate, a frequent headway on too few days is said', () => {
		const someDays = 'Only on some of the days measured';
		expect(fmt.headwayClass(8, { service_coverage: 0.5 }, 0.8)).toBe(someDays);
		expect(fmt.headwayClass(25, { service_coverage: 0.5 }, 0.8)).toBe(someDays);
		expect(fmt.headwayClass(8, { service_coverage: 'n/a' }, 0.8)).toBe(someDays);
		expect(fmt.headwayClass(8, { service_coverage: 0.8 }, 0.8)).toBe('Frequent (≤20 min)');
		// a stop whose coverage is unknown passes on its headway, as the indicator does
		expect(fmt.headwayClass(8, {}, 0.8)).toBe('Frequent (≤20 min)');
		// no gate (the legacy methodologies): the headway alone
		expect(fmt.headwayClass(8, { service_coverage: 0.5 })).toBe('Frequent (≤20 min)');
		expect(fmt.headwayClass(45, { service_coverage: 0.1 }, 0.8)).toBe('Infrequent (>30 min)');
	});

	// One day measured: v1 stores no coverage (`coverage_unmeasured`), and its
	// frequent-service indicators count the stop as not frequent.
	it('under a coverage gate, a headway measured on one day is not called frequent', () => {
		const oneDay = 'Not counted: measured on one day';
		const unmeasured = { service_coverage: null, coverage_unmeasured: true };
		expect(fmt.headwayClass(8, unmeasured, 0.8)).toBe(oneDay);
		expect(fmt.headwayClass(25, unmeasured, 0.8)).toBe(oneDay);
		expect(fmt.headwayClass(45, unmeasured, 0.8)).toBe('Infrequent (>30 min)');
		// no gate (the legacy methodologies, which never store it): the headway alone
		expect(fmt.headwayClass(8, unmeasured)).toBe('Frequent (≤20 min)');
	});
});

describe('fieldRow / tooltipRows', () => {
	it('formats a field; defaults to a plain string when no format given', () => {
		expect(fieldRow({ key: 'name', label: 'Name' }, { name: 'Park' })).toEqual({
			label: 'Name',
			value: 'Park'
		});
		expect(fieldRow({ key: 'h', label: 'Headway', format: fmt.minutes }, { h: 8 })).toEqual({
			label: 'Headway',
			value: '8 min'
		});
	});
	it('drops empty values (null / "" / [])', () => {
		expect(fieldRow({ key: 'name', label: 'Name' }, { name: null })).toBeNull();
		expect(fieldRow({ key: 'name', label: 'Name' }, {})).toBeNull();
		expect(fieldRow({ key: 'modes', label: 'Modes' }, { modes: [] })).toBeNull();
	});
	it('shows a placeholder for an empty value instead of dropping the row', () => {
		const f = { key: 'pop', label: 'Population', format: fmt.count, placeholder: 'No data' };
		expect(fieldRow(f, { pop: 1234 })).toEqual({
			label: 'Population',
			value: (1234).toLocaleString()
		});
		expect(fieldRow(f, {})).toEqual({ label: 'Population', value: 'No data' });
		expect(fieldRow(f, { pop: null })).toEqual({ label: 'Population', value: 'No data' });
	});
	it('keeps only the non-empty rows', () => {
		const d: TooltipDescriptor = {
			fields: [
				{ key: 'a', label: 'A' },
				{ key: 'b', label: 'B' }
			]
		};
		expect(tooltipRows(d, { a: 'x' })).toEqual([{ label: 'A', value: 'x' }]);
	});
});

describe('tooltipTitle', () => {
	it('uses a string title', () => {
		expect(tooltipTitle({ title: 'Study region', fields: [] }, {})).toBe('Study region');
	});
	it('uses a function title', () => {
		expect(
			tooltipTitle({ title: (p) => (p.name as string) ?? 'X', fields: [] }, { name: 'Café' })
		).toBe('Café');
	});
	it('is empty when the title is missing or blank', () => {
		expect(tooltipTitle({ fields: [] }, {})).toBe('');
		expect(tooltipTitle({ title: '  ', fields: [] }, {})).toBe('');
		expect(tooltipTitle({ title: () => '', fields: [] }, {})).toBe('');
	});
});
