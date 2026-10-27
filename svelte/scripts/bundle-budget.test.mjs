import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { budgetFailures, ratchetDue, ratcheted } from './bundle-budget.mjs';

const report = (routes) => ({
	routes: Object.fromEntries(
		Object.entries(routes).map(([route, brotli]) => [route, { initial: { brotli } }])
	)
});
const budgets = {
	maxGrowthPercent: 5,
	ratchet: { headroomPercent: 5, everyMonths: 3, last: '2026-10-26' },
	routes: {
		'/a': { brotliBytes: 1000 },
		'/b': { brotliBytes: 1000 }
	},
	approvals: []
};

test('growth within the limit passes', () => {
	const base = report({ '/a': 200, '/b': 200 });
	assert.deepEqual(budgetFailures(base, report({ '/a': 200, '/b': 210 }), budgets), []);
});

test('growth over the limit fails', () => {
	const failures = budgetFailures(
		report({ '/a': 200, '/b': 200 }),
		report({ '/a': 200, '/b': 211 }),
		budgets
	);
	assert.equal(failures.length, 1);
	assert.match(failures[0], /\/b grew 5\.5%/);
});

test('an approval raises the limit for its route only', () => {
	const approved = {
		...budgets,
		approvals: [{ route: '/b', maxGrowthPercent: 20, reason: 'r', pr: 1 }]
	};
	const base = report({ '/a': 200, '/b': 200 });
	const head = report({ '/a': 230, '/b': 230 });
	assert.deepEqual(
		budgetFailures(base, head, approved).map((failure) => failure.split(' ')[0]),
		['/a']
	);
});

test('every route is held to its budget', () => {
	const failures = budgetFailures(null, report({ '/a': 1001, '/b': 1000 }), budgets);
	assert.deepEqual(failures, ['/a is 1001 B Brotli, over its budget of 1000 B']);
});

test('a route without a budget fails, and says what its budget would be', () => {
	const failures = budgetFailures(null, report({ '/a': 900, '/b': 900, '/c': 200 }), budgets);
	assert.deepEqual(failures, ['/c has no budget: add one at its size plus 5%, 210 B']);
});

test('a budget for a route the build no longer has fails', () => {
	const failures = budgetFailures(null, report({ '/a': 900 }), budgets);
	assert.deepEqual(failures, ['/b has a budget but no page: remove it']);
});

test('the ratchet is due a quarter after the last one', () => {
	assert.equal(ratchetDue(budgets, new Date('2027-01-25T23:59:59Z')), false);
	assert.equal(ratchetDue(budgets, new Date('2027-01-26T00:00:00Z')), true);
});

test('the ratchet lowers each budget to its size plus 5%, and never raises one', () => {
	const next = ratcheted(
		budgets,
		report({ '/a': 800, '/b': 990, '/c': 100 }),
		new Date('2027-01-27T10:00:00Z')
	);
	assert.deepEqual(next.routes, {
		'/a': { brotliBytes: 840 },
		'/b': { brotliBytes: 1000 },
		'/c': { brotliBytes: 105 }
	});
	assert.equal(next.ratchet.last, '2027-01-27');
	assert.equal(ratchetDue(next, new Date('2027-01-27T10:00:00Z')), false);
});

test('the ratchet drops the budget of a route that is gone', () => {
	const next = ratcheted(budgets, report({ '/a': 800 }), new Date('2027-01-27T10:00:00Z'));
	assert.deepEqual(Object.keys(next.routes), ['/a']);
});

test('the committed budgets are whole bytes, one per route, with a ratchet date', () => {
	const committed = JSON.parse(readFileSync(new URL('./bundle-budgets.json', import.meta.url)));
	assert.equal(committed.maxGrowthPercent, 5);
	assert.deepEqual(Object.keys(committed.ratchet), ['headroomPercent', 'everyMonths', 'last']);
	assert.equal(committed.ratchet.headroomPercent, 5);
	assert.equal(committed.ratchet.everyMonths, 3);
	assert.match(committed.ratchet.last, /^\d{4}-\d{2}-\d{2}$/);
	assert.ok(Object.keys(committed.routes).length > 0);
	for (const [route, budget] of Object.entries(committed.routes)) {
		assert.deepEqual(Object.keys(budget), ['brotliBytes'], route);
		assert.ok(Number.isInteger(budget.brotliBytes) && budget.brotliBytes > 0, route);
	}
});
