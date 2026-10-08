import { describe, expect, it } from 'vitest';
import { roleFromNodeRef, stepLabel } from './pipelineSteps';

describe('roleFromNodeRef', () => {
	it('extracts the integration_role from a loader node_ref', () => {
		expect(roleFromNodeRef('derived.region.derive')).toBe('region');
		expect(roleFromNodeRef('geofabrik.osm.raw_fetch|standardize|to_curated')).toBe('osm');
	});

	it('returns the whole ref for a bare indicator slug', () => {
		expect(roleFromNodeRef('population_per_sqkm')).toBe('population_per_sqkm');
	});
});

describe('stepLabel', () => {
	it('returns the curated label for a known role', () => {
		expect(stepLabel('network')).toBe('Street network');
	});

	it('humanizes an unknown key', () => {
		expect(stepLabel('some_new_loader')).toBe('some new loader');
	});
});
