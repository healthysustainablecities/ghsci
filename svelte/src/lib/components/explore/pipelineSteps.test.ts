import { describe, expect, it } from 'vitest';
import { PIPELINE_STEP_INFO, roleFromNodeRef, stepDescription, stepLabel } from './pipelineSteps';

describe('roleFromNodeRef', () => {
	it('extracts the integration_role from a loader node_ref', () => {
		expect(roleFromNodeRef('derived.region.derive')).toBe('region');
		expect(roleFromNodeRef('geofabrik.osm.raw_fetch|standardize|to_curated')).toBe('osm');
	});

	it('returns the whole ref for a bare indicator slug', () => {
		expect(roleFromNodeRef('population_per_sqkm')).toBe('population_per_sqkm');
	});
});

describe('stepLabel / stepDescription', () => {
	it('returns the curated label + description for a known role', () => {
		expect(stepLabel('network')).toBe('Street network');
		expect(stepDescription('network')).toMatch(/pedestrian/i);
	});

	it('humanizes an unknown key and has no description', () => {
		expect(stepLabel('some_new_loader')).toBe('some new loader');
		expect(stepDescription('some_new_loader')).toBeNull();
	});

	it('every curated step carries both a label and a description', () => {
		for (const [key, info] of Object.entries(PIPELINE_STEP_INFO)) {
			expect(info.label, key).toBeTruthy();
			expect(info.description, key).toBeTruthy();
		}
	});
});
