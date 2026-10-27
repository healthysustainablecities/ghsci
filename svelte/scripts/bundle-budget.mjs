// The bundle gate (docs/architecture/26_FRONTEND_PERFORMANCE.md). Compares two
// `profile-bundle.mjs` reports: a pull request fails when it grows a route's
// initial graph by more than `maxGrowthKiB` Brotli over its merge base, unless an
// approval names the route. That is a heavy dependency reaching a page (MapLibre,
// the schema editor, a chart library), not a feature's or a translation's few KiB.
// Without a base report (a push to main, or a pull request that leaves svelte/
// alone) it reports the sizes and fails nothing, so bundle size never blocks a
// deploy. Under GitHub Actions the sizes also go to the job summary.
//
// Usage: node scripts/bundle-budget.mjs --head <report> [--base <report>]
import { appendFileSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const KIB = 1024;

const kib = (bytes) => (bytes / KIB).toFixed(1);

/** The routes `head` grows past the limit over `base`, one sentence each; empty
 *  when it passes, and always empty without a base. */
export function growthFailures(base, head, budget) {
	if (!base) return [];
	const failures = [];
	for (const [route, { initial }] of Object.entries(head.routes)) {
		const was = base.routes[route]?.initial.brotli;
		if (was === undefined) continue;
		const approval = budget.approvals.find((entry) => entry.route === route);
		const limit = approval?.maxGrowthKiB ?? budget.maxGrowthKiB;
		const grown = (initial.brotli - was) / KIB;
		if (grown > limit) {
			failures.push(
				`${route} grew ${grown.toFixed(1)} KiB Brotli (${was} → ${initial.brotli} B), over its ${limit} KiB limit`
			);
		}
	}
	return failures;
}

/** One row per route: its size, and with a base, its change or `new`. */
export function sizeRows(base, head) {
	return Object.entries(head.routes).map(([route, { initial }]) => {
		const was = base?.routes[route]?.initial.brotli;
		const change =
			was === undefined
				? base
					? 'new'
					: ''
				: `${initial.brotli >= was ? '+' : '−'}${kib(Math.abs(initial.brotli - was))}`;
		return { route, 'brotli KiB': kib(initial.brotli), 'change KiB': change };
	});
}

/** The rows as a Markdown table for the job summary. */
export function summary(rows) {
	const lines = [
		'### Initial graph per route (Brotli)',
		'',
		'| Route | KiB | Change over the base |',
		'|---|---:|---:|',
		...rows.map((row) => `| \`${row.route}\` | ${row['brotli KiB']} | ${row['change KiB']} |`)
	];
	return `${lines.join('\n')}\n`;
}

if (import.meta.main) {
	const read = (path) => JSON.parse(readFileSync(resolve(process.cwd(), path), 'utf8'));
	const flag = (name) => {
		const index = process.argv.indexOf(name);
		return index === -1 ? null : process.argv[index + 1];
	};
	const head = read(flag('--head') ?? '');
	const base = flag('--base') ? read(flag('--base')) : null;
	const budget = read(resolve(import.meta.dirname, 'bundle-budgets.json'));
	const rows = sizeRows(base, head);
	console.table(Object.fromEntries(rows.map(({ route, ...row }) => [route, row])));
	if (process.env.GITHUB_STEP_SUMMARY) {
		appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary(rows));
	}
	const failures = growthFailures(base, head, budget);
	for (const failure of failures) console.error(`::error::${failure}`);
	process.exitCode = failures.length ? 1 : 0;
}
