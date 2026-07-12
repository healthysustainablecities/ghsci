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
	it('formats minutes / area / int', () => {
		expect(fmt.minutes(7.6)).toBe('8 min');
		expect(fmt.km2(1.234)).toBe('1.2 km²');
		expect(fmt.int(12345)).toBe((12345).toLocaleString());
	});
	it('count rounds a (possibly fractional) value with locale grouping', () => {
		expect(fmt.count(12345.6)).toBe((12346).toLocaleString());
		expect(fmt.count(999)).toBe((999).toLocaleString());
	});
	it('formats lists', () => {
		expect(fmt.list(['bus', 'rail'])).toBe('bus, rail');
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
		expect(fieldRow({ key: 'modes', label: 'Modes', format: fmt.list }, { modes: [] })).toBeNull();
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
		expect(tooltipTitle({ title: 'Study region', fields: [] }, {}, 'fallback')).toBe(
			'Study region'
		);
	});
	it('uses a function title', () => {
		expect(
			tooltipTitle({ title: (p) => (p.name as string) ?? 'X', fields: [] }, { name: 'Café' }, 'fb')
		).toBe('Café');
	});
	it('falls back when the title is missing or blank', () => {
		expect(tooltipTitle({ fields: [] }, {}, 'Open space')).toBe('Open space');
		expect(tooltipTitle({ title: '  ', fields: [] }, {}, 'fb')).toBe('fb');
		expect(tooltipTitle({ title: () => '', fields: [] }, {}, 'fb')).toBe('fb');
	});
});
