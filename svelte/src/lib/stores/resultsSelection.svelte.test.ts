import { describe, expect, it } from 'vitest';
import { ResultsSelection } from './resultsSelection.svelte';

describe('ResultsSelection', () => {
	it('selects a metric with its result set, and clears', () => {
		const s = new ResultsSelection();
		expect(s.selectedSlug).toBeNull();
		expect(s.selectedResultSetId).toBeNull();

		s.selectMetric('population_per_sqkm', 'rs-1');
		expect(s.selectedSlug).toBe('population_per_sqkm');
		expect(s.selectedResultSetId).toBe('rs-1');

		s.clear();
		expect(s.selectedSlug).toBeNull();
		expect(s.selectedResultSetId).toBeNull();
	});
});
