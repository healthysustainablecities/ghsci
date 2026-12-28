import { describe, expect, it } from 'vitest';
import { activeProjectSection, projectSectionHref, projectSwitchHref } from './sections';

describe('project navigation registry', () => {
	it('encodes the durable project destinations', () => {
		expect(projectSectionHref('p1', 'overview')).toBe('/projects/p1');
		expect(projectSectionHref('p1', 'analysis')).toBe('/projects/p1/analysis');
		expect(projectSectionHref('p1', 'data')).toBe('/projects/p1/data');
		expect(projectSectionHref('p1', 'settings')).toBe('/projects/p1/settings/project');
	});

	it('matches nested sections without prefix collisions or cross-project leakage', () => {
		expect(activeProjectSection('/projects/p1/settings/pipeline', 'p1')).toBe('settings');
		expect(activeProjectSection('/projects/p1/analysis-extra', 'p1')).toBeNull();
		expect(activeProjectSection('/projects/p2/analysis', 'p1')).toBeNull();
	});

	it('preserves project context on switches and falls back safely outside projects', () => {
		expect(projectSwitchHref('/projects/p1/settings/pipeline', 'p2')).toBe(
			'/projects/p2/settings/pipeline'
		);
		expect(projectSwitchHref('/preferences', 'p2')).toBe('/projects/p2');
	});
});
