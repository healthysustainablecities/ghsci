import { describe, expect, it } from 'vitest';
import { ResultsSelection } from './resultsSelection.svelte';

describe('ResultsSelection', () => {
	it('starts empty with no active range', () => {
		const s = new ResultsSelection();
		expect(s.hoveredValue).toBeNull();
		expect(s.hoverRange).toBeNull();
		expect(s.brushedRange).toBeNull();
		expect(s.activeRange).toBeNull();
	});

	it('exposes the hover range as the active range when no brush is set', () => {
		const s = new ResultsSelection();
		s.setHoverRange([10, 20]);
		expect(s.activeRange).toEqual([10, 20]);
	});

	it('a sticky brush wins over a transient hover preview', () => {
		const s = new ResultsSelection();
		s.setHoverRange([10, 20]);
		s.setBrush([100, 200]);
		expect(s.activeRange).toEqual([100, 200]);
		// Clearing the brush falls back to the hover preview.
		s.setBrush(null);
		expect(s.activeRange).toEqual([10, 20]);
	});

	it('tracks the hovered value independently of the range', () => {
		const s = new ResultsSelection();
		s.setHoveredValue(42);
		expect(s.hoveredValue).toBe(42);
		expect(s.activeRange).toBeNull();
	});

	it('clear() resets every field', () => {
		const s = new ResultsSelection();
		s.setHoveredValue(42);
		s.setHoverRange([1, 2]);
		s.setBrush([3, 4]);
		s.clear();
		expect(s.hoveredValue).toBeNull();
		expect(s.hoverRange).toBeNull();
		expect(s.brushedRange).toBeNull();
		expect(s.activeRange).toBeNull();
	});

	it('refreshResultSetId repoints the SAME metric at a recompute id, preserving view state', () => {
		const s = new ResultsSelection();
		s.selectMetric('population_per_sqkm', 'rs-old');
		s.setCompareLegacy(true);
		s.setBrush([10, 20]);
		// A recompute mints a new result_set id for the unchanged slug.
		s.refreshResultSetId('rs-new');
		expect(s.selectedResultSetId).toBe('rs-new');
		expect(s.selectedSlug).toBe('population_per_sqkm'); // slug unchanged
		// View state is preserved (unlike selectMetric, which resets it).
		expect(s.compareLegacy).toBe(true);
		expect(s.brushedRange).toEqual([10, 20]);
	});

	it('refreshResultSetId is a no-op when the id is unchanged', () => {
		const s = new ResultsSelection();
		s.selectMetric('m', 'rs1');
		s.setBrush([1, 2]);
		s.refreshResultSetId('rs1');
		expect(s.selectedResultSetId).toBe('rs1');
		expect(s.brushedRange).toEqual([1, 2]);
	});
});
