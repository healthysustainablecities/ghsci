// The bundle gate (docs/architecture/26_FRONTEND_PERFORMANCE.md). Compares two
// `profile-bundle.mjs` reports against `bundle-budgets.json`:
//   - relative: no route's initial graph grows by more than `maxGrowthPercent`
//     Brotli over the base, unless an approval names the route;
//   - absolute: every route stays within its `brotliBytes`, and every route the
//     build has carries one;
//   - the ratchet: a quarter (`ratchet.everyMonths`) after `ratchet.last`, the
//     budgets are due to come down to each route's size plus `headroomPercent`.
//     Overdue fails a pull request, which is where it can be done; elsewhere it
//     is a warning, so a date never blocks a deploy.
// Without a base report only the absolute checks run (the deploy box has no base
// build to compare against).
//
// Usage: node scripts/bundle-budget.mjs --head <report> [--base <report>]
//        node scripts/bundle-budget.mjs --head <report> --ratchet
//          rewrites bundle-budgets.json: each budget lowered to its route's size
//          plus the headroom (never raised), new routes added, gone ones dropped,
//          and `ratchet.last` set to today.
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

/** A route's budget at its size plus the headroom, in whole bytes. */
const withHeadroom = (brotli, budgets) =>
	Math.ceil(brotli * (1 + budgets.ratchet.headroomPercent / 100));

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
		if (!budget) {
			failures.push(
				`${route} has no budget: add one at its size plus ${budgets.ratchet.headroomPercent}%, ${withHeadroom(initial.brotli, budgets)} B`
			);
		} else if (initial.brotli > budget.brotliBytes) {
			failures.push(
				`${route} is ${initial.brotli} B Brotli, over its budget of ${budget.brotliBytes} B`
			);
		}
	}
	for (const route of Object.keys(budgets.routes)) {
		if (!head.routes[route]) failures.push(`${route} has a budget but no page: remove it`);
	}
	return failures;
}

/** Whether a quarter has passed since the last ratchet. */
export function ratchetDue(budgets, today) {
	const due = new Date(`${budgets.ratchet.last}T00:00:00Z`);
	due.setUTCMonth(due.getUTCMonth() + budgets.ratchet.everyMonths);
	return today >= due;
}

/** The budgets after a ratchet on `head`: each route's budget is the lower of the
 *  one it has and its size plus the headroom. */
export function ratcheted(budgets, head, today) {
	const routes = Object.fromEntries(
		Object.entries(head.routes).map(([route, { initial }]) => {
			const now = withHeadroom(initial.brotli, budgets);
			const had = budgets.routes[route]?.brotliBytes ?? Infinity;
			return [route, { brotliBytes: Math.min(had, now) }];
		})
	);
	return {
		...budgets,
		ratchet: { ...budgets.ratchet, last: today.toISOString().slice(0, 10) },
		routes
	};
}

if (import.meta.main) {
	const read = (path) => JSON.parse(readFileSync(resolve(process.cwd(), path), 'utf8'));
	const flag = (name) => {
		const index = process.argv.indexOf(name);
		return index === -1 ? null : process.argv[index + 1];
	};
	const head = read(flag('--head') ?? '');
	const base = flag('--base') ? read(flag('--base')) : null;
	const budgetsPath = resolve(import.meta.dirname, 'bundle-budgets.json');
	const budgets = read(budgetsPath);
	const today = new Date();
	if (process.argv.includes('--ratchet')) {
		const next = ratcheted(budgets, head, today);
		writeFileSync(budgetsPath, `${JSON.stringify(next, null, '\t')}\n`);
		console.log(
			`${Object.keys(next.routes).length} route budgets ratcheted on ${next.ratchet.last}`
		);
		process.exit(0);
	}
	const failures = budgetFailures(base, head, budgets);
	console.table(
		Object.fromEntries(
			Object.entries(head.routes).map(([route, { initial }]) => {
				const was = base?.routes[route]?.initial.brotli;
				const budget = budgets.routes[route]?.brotliBytes;
				return [
					route,
					{
						'brotli KiB': (initial.brotli / 1024).toFixed(1),
						'base KiB': was ? (was / 1024).toFixed(1) : '',
						change: was ? `${(((initial.brotli - was) / was) * 100).toFixed(1)}%` : '',
						'budget KiB': budget ? (budget / 1024).toFixed(1) : '',
						headroom: budget ? `${(((budget - initial.brotli) / budget) * 100).toFixed(1)}%` : ''
					}
				];
			})
		)
	);
	if (ratchetDue(budgets, today)) {
		const notice = `the quarterly budget ratchet is due (last ${budgets.ratchet.last}): run \`node scripts/bundle-budget.mjs --head <report> --ratchet\` and commit scripts/bundle-budgets.json`;
		if (base) failures.push(notice);
		else console.warn(`::warning::${notice}`);
	}
	for (const failure of failures) console.error(`::error::${failure}`);
	process.exitCode = failures.length ? 1 : 0;
}
