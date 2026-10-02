import { expect, test } from 'vitest';

import { reloadsOntoNewDeployment } from './deployment';

const at = (pathname: string) => ({ url: { pathname } });
const move = { willUnload: false, from: at('/projects/p1'), to: at('/projects/p1/analysis') };
const ready = { updated: true, draftSynced: true };

test.each([
	['a page change after a new deployment', move, ready, true],
	['no new deployment', move, { ...ready, updated: false }, false],
	['draft edits still unsaved', move, { ...ready, draftSynced: false }, false],
	['the browser is already leaving', { ...move, willUnload: true }, ready, false],
	['no destination', { ...move, to: null }, ready, false],
	['a query-only change', { ...move, to: at('/projects/p1') }, ready, false],
	['the first navigation', { ...move, from: null }, ready, true]
])('%s', (_, navigation, state, expected) => {
	expect(reloadsOntoNewDeployment(navigation, state)).toBe(expected);
});
