import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { loadLayerVisibility, saveLayerVisibility } from './exploreLayerVisibility';

describe('exploreLayerVisibility', () => {
	beforeEach(() => localStorage.clear());
	afterEach(() => localStorage.clear());

	it('returns {} when nothing is stored', () => {
		expect(loadLayerVisibility('proj-a')).toEqual({});
	});

	it('round-trips a project visibility map', () => {
		saveLayerVisibility('proj-a', { grid_cell: true, poi: false });
		expect(loadLayerVisibility('proj-a')).toEqual({ grid_cell: true, poi: false });
	});

	it('isolates visibility per project (no cross-project bleed)', () => {
		saveLayerVisibility('proj-a', { grid_cell: true });
		saveLayerVisibility('proj-b', { grid_cell: false, network: true });
		// Saving B must not clobber A.
		expect(loadLayerVisibility('proj-a')).toEqual({ grid_cell: true });
		expect(loadLayerVisibility('proj-b')).toEqual({ grid_cell: false, network: true });
	});

	it('replaces a project map on re-save', () => {
		saveLayerVisibility('proj-a', { grid_cell: true, poi: true });
		saveLayerVisibility('proj-a', { grid_cell: false });
		expect(loadLayerVisibility('proj-a')).toEqual({ grid_cell: false });
	});

	it('is a no-op / empty for a blank project id', () => {
		saveLayerVisibility('', { grid_cell: true });
		expect(localStorage.getItem('ghsci_explore_layers')).toBeNull();
		expect(loadLayerVisibility('')).toEqual({});
	});
});
