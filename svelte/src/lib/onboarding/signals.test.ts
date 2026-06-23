import { describe, expect, it } from 'vitest';
import { computeSignals, setupState } from './signals';
import { defaultProjectDraft } from '$lib/stores/project/defaults';
import type { AnalysisState } from '$lib/api/analysis';
import type { IndicatorListItem } from '$lib/api/indicators';

const config = defaultProjectDraft();

// --- Modular fixtures --------------------------------------------------------
// A component status, optionally with reason codes (only `analysis()` needs the
// codes; most cases pass a bare status string).
type Comp = string | { status: string; reason_codes: string[] };

function comp(c: Comp) {
	return (
		typeof c === 'string'
			? { status: c, run_id: null, reason_codes: [] }
			: { status: c.status, run_id: null, reason_codes: c.reason_codes }
	) as never;
}

function analysis(
	over: Partial<Record<'map_layers' | 'indicators' | 'results', Comp>>
): AnalysisState {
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

/** An indicator catalog of `total` items, `computedCount` of them computed. */
function catalog(computedCount: number, total = 3): IndicatorListItem[] {
	return Array.from(
		{ length: total },
		(_, i) => ({ slug: `i${i}`, computed: i < computedCount }) as never
	);
}

// A running map build, exactly as the backend reports it (analysis_state.py:131-145):
// map_layers → running; indicators/results → bare `stale` with NO reason codes.
const BUILDING = analysis({ map_layers: 'running', indicators: 'stale', results: 'stale' });

describe('computeSignals — workflow milestones', () => {
	it('reports unknown (not todo) while queries load with no data', () => {
		const s = computeSignals({ config, analysis: undefined, indicators: undefined, loading: true });
		expect(s.ingest).toBe('unknown');
		expect(s.indicators).toBe('unknown');
		expect(s.results).toBe('unknown');
	});

	it('reports todo, not unknown, once loaded with no progress', () => {
		const s = computeSignals({
			config,
			analysis: analysis({}),
			indicators: catalog(0),
			loading: false
		});
		expect(s.ingest).toBe('todo');
		expect(s.indicators).toBe('todo');
		expect(s.results).toBe('todo');
	});

	it('ingest done once map layers are built (current or stale)', () => {
		expect(
			computeSignals({
				config,
				analysis: analysis({ map_layers: 'current' }),
				indicators: catalog(0),
				loading: false
			}).ingest
		).toBe('done');
		expect(
			computeSignals({
				config,
				analysis: analysis({ map_layers: 'stale' }),
				indicators: catalog(0),
				loading: false
			}).ingest
		).toBe('done');
	});

	it('indicators done is driven by the catalog, NOT the freshness status', () => {
		// Any computed indicator → done, regardless of the (stale) analysis status.
		const done = computeSignals({
			config,
			analysis: analysis({ map_layers: 'current', indicators: 'stale' }),
			indicators: catalog(1),
			loading: false
		});
		expect(done.indicators).toBe('done');
	});

	it('REGRESSION: building the map does NOT mark indicators done', () => {
		// The bug: backend reports indicators `stale` (no reason codes) during a build,
		// before any compute has run. The catalog (0 computed) is the source of truth.
		const s = computeSignals({
			config,
			analysis: BUILDING,
			indicators: catalog(0),
			loading: false
		});
		expect(s.ingest).toBe('todo'); // map is running, not yet built
		expect(s.indicators).toBe('todo'); // nothing computed yet
	});

	it('REGRESSION: fresh project (no map) does NOT mark indicators done', () => {
		// Backend reports indicators `stale` + missing_indicator_results when map missing.
		const s = computeSignals({
			config,
			analysis: analysis({
				map_layers: 'missing',
				indicators: { status: 'stale', reason_codes: ['missing_indicator_results'] }
			}),
			indicators: catalog(0),
			loading: false
		});
		expect(s.ingest).toBe('todo');
		expect(s.indicators).toBe('todo');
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
