import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { growthFailures, sizeRows, summary } from './bundle-budget.mjs';

const KIB = 1024;
const report = (routes) => ({
	routes: Object.fromEntries(
		Object.entries(routes).map(([route, brotli]) => [route, { initial: { brotli } }])
	)
});
const budget = { maxGrowthKiB: 15, approvals: [] };

test('growth up to the limit passes, and shrinking does', () => {
	const base = report({ '/a': 160 * KIB, '/b': 160 * KIB });
	const head = report({ '/a': 175 * KIB, '/b': 150 * KIB });
	assert.deepEqual(growthFailures(base, head, budget), []);
});

test('growth over the limit fails, naming the route and the bytes', () => {
	const base = report({ '/a': 160 * KIB, '/b': 160 * KIB });
	const head = report({ '/a': 160 * KIB, '/b': 176 * KIB });
	assert.deepEqual(growthFailures(base, head, budget), [
		`/b grew 16.0 KiB Brotli (${160 * KIB} → ${176 * KIB} B), over its 15 KiB limit`
	]);
});

test('an approval raises the limit for its route only', () => {
	const approved = {
		...budget,
		approvals: [{ route: '/b', maxGrowthKiB: 100, reason: 'r', pr: 1 }]
	};
	const base = report({ '/a': 160 * KIB, '/b': 160 * KIB });
	const head = report({ '/a': 220 * KIB, '/b': 220 * KIB });
	assert.deepEqual(
		growthFailures(base, head, approved).map((failure) => failure.split(' ')[0]),
		['/a']
	);
});

test('without a base nothing fails, however large the build', () => {
	assert.deepEqual(growthFailures(null, report({ '/a': 900 * KIB }), budget), []);
});

test('a route the base does not have is reported as new, not failed', () => {
	const base = report({ '/a': 160 * KIB });
	const head = report({ '/a': 160 * KIB, '/c': 400 * KIB });
	assert.deepEqual(growthFailures(base, head, budget), []);
	assert.deepEqual(sizeRows(base, head), [
		{ route: '/a', 'brotli KiB': '160.0', 'change KiB': '+0.0' },
		{ route: '/c', 'brotli KiB': '400.0', 'change KiB': 'new' }
	]);
});

test('the rows give each change signed, and none without a base', () => {
	const head = report({ '/a': 170 * KIB, '/b': 150 * KIB });
	assert.deepEqual(
		sizeRows(report({ '/a': 160 * KIB, '/b': 155 * KIB }), head).map((row) => row['change KiB']),
		['+10.0', '−5.0']
	);
	assert.deepEqual(
		sizeRows(null, head).map((row) => row['change KiB']),
		['', '']
	);
});

test('the summary is a Markdown table, one line per route', () => {
	const text = summary(sizeRows(null, report({ '/a': 160 * KIB })));
	assert.match(text, /^\| Route \| KiB \| Change over the base \|$/m);
	assert.match(text, /^\| `\/a` \| 160\.0 \| {2}\|$/m);
});

test('the committed file is the growth limit and reviewed approvals, nothing else', () => {
	const committed = JSON.parse(readFileSync(new URL('./bundle-budgets.json', import.meta.url)));
	assert.deepEqual(Object.keys(committed), ['maxGrowthKiB', 'approvals']);
	assert.equal(committed.maxGrowthKiB, 15);
	for (const approval of committed.approvals) {
		assert.deepEqual(Object.keys(approval).sort(), ['maxGrowthKiB', 'pr', 'reason', 'route']);
	}
});
