import { describe, expect, it } from 'vitest';
import { projectPath, projectRouteOf } from './paths';

describe('projectRouteOf', () => {
	it('splits a project route into id and section', () => {
		expect(projectRouteOf('/projects/p1/settings/study-area')).toEqual({
			projectId: 'p1',
			section: 'settings/study-area'
		});
	});

	it('reports an empty section for the project root, with or without a trailing slash', () => {
		expect(projectRouteOf('/projects/p1')).toEqual({ projectId: 'p1', section: '' });
		expect(projectRouteOf('/projects/p1/')).toEqual({ projectId: 'p1', section: '' });
	});

	it('reports nothing for a non-project address', () => {
		expect(projectRouteOf('/')).toEqual({ projectId: '', section: '' });
		expect(projectRouteOf('/preferences')).toEqual({ projectId: '', section: '' });
		expect(projectRouteOf('/projects')).toEqual({ projectId: '', section: '' });
	});

	it('round-trips through projectPath — the switcher relies on this', () => {
		for (const path of [
			'/projects/p1',
			'/projects/p1/analysis',
			'/projects/p1/settings/pipeline'
		]) {
			const { projectId, section } = projectRouteOf(path);
			expect(projectPath(projectId, section)).toBe(path);
		}
	});
});
