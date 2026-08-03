import { describe, expect, it } from 'vitest';

import { phaseState } from './model';

// `phaseState` picks WHICH axis a row shows — the run status of an execution, or
// the freshness of an output — and then has to label from that same axis. Getting
// the two out of step is how a raw enum reaches the screen.
describe('phaseState picks one axis and labels from it', () => {
	it('shows freshness for a settled phase', () => {
		expect(phaseState({ status: 'succeeded', freshness: 'current' }).label).toBe('Up to date');
		expect(phaseState({ status: 'not_started', freshness: 'missing' }).label).toBe('Not run');
		expect(phaseState({ status: 'not_started', freshness: 'unavailable' }).label).toBe(
			'Not available'
		);
	});

	it('shows the run status while executing, or after it stopped', () => {
		expect(phaseState({ status: 'running', freshness: 'current' }).label).toBe('Running');
		expect(phaseState({ status: 'failed', freshness: 'current' }).label).toBe('Stopped');
		expect(phaseState({ status: 'cancelled', freshness: 'current' }).label).toBe('Cancelled');
	});

	// Regression: with no freshness the row falls back to `status`, which is a RUN
	// status — labelling it from the freshness table printed `not_started` verbatim.
	it('labels a freshness-less row from the run table, never the raw enum', () => {
		const state = phaseState({ status: 'not_started' });
		expect(state.label).toBe('Not started');
		expect(state.condition).toBe('none');
	});

	it('falls back to the raw value only for a status neither table knows', () => {
		expect(phaseState({ status: 'invented' }).label).toBe('invented');
	});
});
