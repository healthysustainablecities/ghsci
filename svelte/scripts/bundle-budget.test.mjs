import { test } from 'node:test';
import assert from 'node:assert/strict';
import { budgetFailures } from './bundle-budget.mjs';

const report = (routes) => ({
	routes: Object.fromEntries(
		Object.entries(routes).map(([route, brotli]) => [route, { initial: { brotli } }])
	)
});
const budgets = {
	maxGrowthPercent: 5,
	routes: {
		'/a': { brotliBytes: 1000, enforced: true },
		'/b': { brotliBytes: 100, enforced: false }
	},
	approvals: []
};

test('growth within the limit passes', () => {
	assert.deepEqual(budgetFailures(report({ '/b': 200 }), report({ '/b': 210 }), budgets), []);
});

test('growth over the limit fails, even on an unbudgeted route', () => {
	const failures = budgetFailures(report({ '/c': 200 }), report({ '/c': 211 }), budgets);
	assert.equal(failures.length, 1);
	assert.match(failures[0], /\/c grew 5\.5%/);
});

test('an approval raises the limit for its route only', () => {
	const approved = {
		...budgets,
		approvals: [{ route: '/b', maxGrowthPercent: 20, reason: 'r', pr: 1 }]
	};
	const base = report({ '/b': 200, '/c': 200 });
	const head = report({ '/b': 230, '/c': 230 });
	assert.deepEqual(
		budgetFailures(base, head, approved).map((failure) => failure.split(' ')[0]),
		['/c']
	);
});

test('an enforced route over its budget fails; an unenforced one does not', () => {
	const failures = budgetFailures(null, report({ '/a': 1001, '/b': 5000 }), budgets);
	assert.deepEqual(failures, ['/a is 1001 B Brotli, over its enforced budget of 1000 B']);
});

test('a new route is held only to its absolute budget', () => {
	assert.deepEqual(budgetFailures(report({}), report({ '/a': 900, '/c': 50 }), budgets), []);
});
