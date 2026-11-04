import { describe, expect, it } from 'vitest';
import type { ArtifactStatus, ProjectWorkspaceManifest } from './workspace';

describe('workspace API generated contract', () => {
	it('keeps artifact state and permitted actions as closed vocabularies', () => {
		const status: ArtifactStatus = 'available';
		const action: ProjectWorkspaceManifest['actions'][number] = 'run_workflow';
		const manifest = {
			schema_version: 1,
			project_id: 'p1',
			condition: 'missing',
			reason_codes: [],
			active_workflow_id: null,
			failed_phase_run_id: null,
			readiness: { configured: true, runnable: true, blockers: [] },
			phases: [],
			actions: [action],
			prepared_layers: { status, generation: null, reason_codes: [], items: [] },
			map_indicators: { status: 'absent', reason_codes: [], items: [] },
			city_indicators: { status: 'absent', reason_codes: [], items: [] },
			area_indicators: { status: 'absent', reason_codes: [], items: [] },
			reports: { status: 'absent', items: [] }
		} satisfies ProjectWorkspaceManifest;

		expect(manifest.actions).toEqual(['run_workflow']);
		expect(manifest.prepared_layers.status).toBe('available');
	});
});
