import { describe, expect, it } from 'vitest';
import { ResultsSelection } from './resultsSelection.svelte';

describe('ResultsSelection', () => {
	it('starts with nothing selected', () => {
		const s = new ResultsSelection();
		expect(s.selectedSlug).toBeNull();
		expect(s.selectedResultSetId).toBeNull();
	});

	it('selectMetric records the slug and its result_set id', () => {
		const s = new ResultsSelection();
		s.selectMetric('population_per_sqkm', 'rs-1');
		expect(s.selectedSlug).toBe('population_per_sqkm');
		expect(s.selectedResultSetId).toBe('rs-1');
	});

	it('refreshResultSetId repoints the SAME metric at a recompute id', () => {
		const s = new ResultsSelection();
		s.selectMetric('population_per_sqkm', 'rs-old');
		// A recompute mints a new result_set id for the unchanged slug.
		s.refreshResultSetId('rs-new');
		expect(s.selectedResultSetId).toBe('rs-new');
		expect(s.selectedSlug).toBe('population_per_sqkm');
	});

	it('refreshResultSetId is a no-op when the id is unchanged', () => {
		const s = new ResultsSelection();
		s.selectMetric('m', 'rs1');
		s.refreshResultSetId('rs1');
		expect(s.selectedResultSetId).toBe('rs1');
	});

	it('clear() resets the selection', () => {
		const s = new ResultsSelection();
		s.selectMetric('m', 'rs1');
		s.clear();
		expect(s.selectedSlug).toBeNull();
		expect(s.selectedResultSetId).toBeNull();
	});
});
