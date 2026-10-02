// The bundle gate (docs/architecture/26_FRONTEND_PERFORMANCE.md). Compares two
// `profile-bundle.mjs` reports against `bundle-budgets.json`:
//   - relative: no route's initial graph grows by more than `maxGrowthPercent`
//     Brotli over the base, unless an approval names the route;
//   - absolute: an `enforced` route stays within its `brotliBytes`.
// Without a base report only the absolute check runs (the deploy box has no base
// build to compare against).
//
// Usage: node scripts/bundle-budget.mjs --head <report> [--base <report>]
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

/** The ways `head` breaks the budgets, one sentence each; empty when it passes. */
export function budgetFailures(base, head, budgets) {
	const failures = [];
	for (const [route, { initial }] of Object.entries(head.routes)) {
		const was = base?.routes[route]?.initial.brotli;
		if (was) {
			const approval = budgets.approvals.find((entry) => entry.route === route);
			const limit = approval?.maxGrowthPercent ?? budgets.maxGrowthPercent;
			const growth = ((initial.brotli - was) / was) * 100;
			if (growth > limit) {
				failures.push(
					`${route} grew ${growth.toFixed(1)}% Brotli (${was} → ${initial.brotli} B), over its ${limit}% limit`
				);
			}
		}
		const budget = budgets.routes[route];
		if (budget?.enforced && initial.brotli > budget.brotliBytes) {
			failures.push(
				`${route} is ${initial.brotli} B Brotli, over its enforced budget of ${budget.brotliBytes} B`
			);
		}
	}
	return failures;
}

if (import.meta.main) {
	const read = (path) => JSON.parse(readFileSync(resolve(process.cwd(), path), 'utf8'));
	const flag = (name) => {
		const index = process.argv.indexOf(name);
		return index === -1 ? null : process.argv[index + 1];
	};
	const head = read(flag('--head') ?? '');
	const base = flag('--base') ? read(flag('--base')) : null;
	const budgets = read(resolve(import.meta.dirname, 'bundle-budgets.json'));
	const failures = budgetFailures(base, head, budgets);
	console.table(
		Object.fromEntries(
			Object.entries(head.routes).map(([route, { initial }]) => {
				const was = base?.routes[route]?.initial.brotli;
				return [
					route,
					{
						'brotli KiB': (initial.brotli / 1024).toFixed(1),
						'base KiB': was ? (was / 1024).toFixed(1) : '',
						change: was ? `${(((initial.brotli - was) / was) * 100).toFixed(1)}%` : '',
						budget: budgets.routes[route]
							? `${(budgets.routes[route].brotliBytes / 1024).toFixed(0)} KiB${budgets.routes[route].enforced ? ' (enforced)' : ''}`
							: ''
					}
				];
			})
		)
	);
	for (const failure of failures) console.error(`::error::${failure}`);
	process.exitCode = failures.length ? 1 : 0;
}
