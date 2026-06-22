import { describe, expect, it } from 'vitest';
import { computeSignals, setupState } from './signals';
import { defaultProjectDraft } from '$lib/stores/project/defaults';
import type { AnalysisState } from '$lib/api/analysis';

const config = defaultProjectDraft();

function analysis(
	over: Partial<Record<'map_layers' | 'indicators' | 'results', string>>
): AnalysisState {
	const comp = (status: string) => ({ status, run_id: null, reason_codes: [] }) as never;
	return {
		project_id: 'p',
		map_layers: comp(over.map_layers ?? 'missing'),
		indicators: comp(over.indicators ?? 'missing'),
		results: comp(over.results ?? 'missing'),
		overall_status: 'missing',
		reasons: [],
		active_run_id: null
	} as AnalysisState;
}

describe('computeSignals — workflow tri-state', () => {
	it('reports unknown (not todo) while queries load with no data', () => {
		const s = computeSignals({ config, analysis: undefined, indicators: undefined, loading: true });
		expect(s.ingest).toBe('unknown');
		expect(s.indicators).toBe('unknown');
		expect(s.results).toBe('unknown');
	});

	it('reports todo, not unknown, once loaded with no progress', () => {
		const s = computeSignals({
			analysis: analysis({}),
			config,
			indicators: [],
			loading: false
		});
		expect(s.ingest).toBe('todo');
		expect(s.indicators).toBe('todo');
		expect(s.results).toBe('todo');
	});

	it('counts current OR stale layers/indicators as done (milestone reached)', () => {
		const s = computeSignals({
			config,
			analysis: analysis({ map_layers: 'current', indicators: 'stale' }),
			indicators: [],
			loading: false
		});
		expect(s.ingest).toBe('done');
		expect(s.indicators).toBe('done');
	});

	it('setupState maps readiness completeness for a fresh project (region missing)', () => {
		const s = computeSignals({
			config,
			analysis: undefined,
			indicators: undefined,
			loading: false
		});
		// defaultProjectDraft has no region set → region is todo.
		expect(setupState(s, 'region')).toBe('todo');
	});
});
