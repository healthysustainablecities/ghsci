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
});
