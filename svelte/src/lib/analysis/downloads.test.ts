import { expect, test } from 'vitest';
import { createDownloads } from './downloads.svelte.js';
import type { AnalysisWorkspace, VisibleLayer } from '#lib/analysis/workspace.js';
import type { PickableMetric } from '#lib/components/analysis/indicatorModel.js';

const metric = (key: string, label: string, rsid: string) =>
	({ key, label, paint: { item: { result_set_id: rsid } } }) as unknown as PickableMetric;

const base = {
	projectId: 'p1',
	metrics: [metric('walk', 'Walkability', 'rs-walk'), metric('food', 'Access to food', 'rs-food')],
	selectedFamilyKey: 'walk',
	layers: [
		{ id: 'network', type_slug: 'network', name: 'Street network', count: 1 } as VisibleLayer
	],
	reports: { status: 'absent', items: [] },
	updateReport: () => {},
	runActive: false,
	pendingPhases: []
} as unknown as AnalysisWorkspace;
const ws = (over: object) => ({ ...base, ...over }) as AnalysisWorkspace;

test('the indicator on the map starts ticked; a layer adds its export URL', () => {
	const d = createDownloads(base);
	expect(d.hrefs).toEqual(['/api/v1/projects/p1/indicator-results/rs-walk/export?format=geojson']);
	d.layerSlugs.add('network');
	d.format = 'csv';
	expect(d.hrefs).toEqual([
		'/api/v1/projects/p1/indicator-results/rs-walk/export?format=csv',
		'/api/v1/projects/p1/layers/network/export'
	]);
});

test('nothing selected, nothing to download', () => {
	expect(createDownloads(ws({ selectedFamilyKey: null })).hrefs).toEqual([]);
});

test('report notes', () => {
	const note = (over: object) => createDownloads(ws(over)).reportNote;
	expect(note({ reports: { status: 'updating', items: [] } })).toEqual({
		text: 'Being made…',
		action: null
	});
	expect(note({ reports: { status: 'stale', items: [{}] } })?.action).toBe('Update report');
	expect(note({ reports: { status: 'failed', items: [] } })?.action).toBe('Try again');
	expect(note({})?.action).toBe('Make the report');
	expect(note({ metrics: [] })).toBeNull();
	expect(note({ reports: { status: 'available', items: [{}] } })).toBeNull();
	// A run is active: the note stays, the action goes.
	expect(note({ reports: { status: 'stale', items: [{}] }, runActive: true })?.action).toBeNull();
	expect(
		note({
			reports: { status: 'stale', items: [{}] },
			runActive: true,
			pendingPhases: ['report_generation']
		})?.text
	).toBe('This run will update it.');
});
