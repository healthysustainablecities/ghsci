import { describe, expect, test } from 'vitest';

import {
	COLUMNS,
	PER_PAGE_CHOICES,
	clampPage,
	displayStatus,
	matches,
	nextUrl,
	readParams,
	sortRows,
	type UserRow
} from './usersTable';

function usage(over: Partial<UserRow['usage']> = {}): UserRow['usage'] {
	return {
		projects_owned: 0,
		workflow_runs: 0,
		last_run_at: null,
		storage_bytes: null,
		storage_measured_at: null,
		...over
	};
}

function row(over: Partial<UserRow> = {}): UserRow {
	return {
		id: 'aaaaaaaa-0000-4000-8000-000000000001',
		email: 'ada@example.org',
		display_name: null,
		role: 'member',
		status: 'active',
		email_verified: true,
		created_at: '2026-07-01T09:00:00Z',
		last_login_at: null,
		totp_confirmed: false,
		deletion_stage: null,
		usage: usage(),
		...over
	};
}

describe('displayed status', () => {
	test('deletion wins over the identity table status', () => {
		// A frozen account is `disabled` in auth.sqlite. Rendering that would make
		// it indistinguishable from one an administrator suspended on purpose.
		expect(displayStatus(row())).toBe('active');
		expect(displayStatus(row({ status: 'disabled' }))).toBe('disabled');
		expect(displayStatus(row({ status: 'disabled', deletion_stage: 'in_progress' }))).toBe(
			'deleting'
		);
		expect(displayStatus(row({ status: 'disabled', deletion_stage: 'failed' }))).toBe(
			'deletion_failed'
		);
	});
});

describe('sorting', () => {
	test('nulls sink in both directions', () => {
		// "Not measured" is not a small value. Reversing the sort must not float
		// every unmeasured account to the top of the table.
		const rows = [
			row({ id: 'a', usage: usage({ projects_owned: null, workflow_runs: 0 }) }),
			row({ id: 'b', usage: usage({ projects_owned: 5, workflow_runs: 0 }) }),
			row({ id: 'c', usage: usage({ projects_owned: 1, workflow_runs: 0 }) })
		];

		expect(sortRows(rows, 'projects', 'asc').map((r) => r.id)).toEqual(['c', 'b', 'a']);
		expect(sortRows(rows, 'projects', 'desc').map((r) => r.id)).toEqual(['b', 'c', 'a']);
	});

	test('ties break on id, so re-sorting never shuffles rows', () => {
		const rows = [row({ id: 'b', role: 'member' }), row({ id: 'a', role: 'member' })];
		expect(sortRows(rows, 'role', 'asc').map((r) => r.id)).toEqual(['a', 'b']);
		expect(sortRows(rows, 'role', 'desc').map((r) => r.id)).toEqual(['a', 'b']);
	});

	test('an unknown sort key falls back instead of throwing', () => {
		// The token comes from the query string, which is user input.
		expect(sortRows([row()], 'no-such-column', 'asc')).toHaveLength(1);
	});
});

describe('search', () => {
	test('matches email and display name, case-insensitively', () => {
		const ada = row({ display_name: 'Ada Lovelace' });
		expect(matches(ada, { q: 'ADA@', role: 'all', status: 'all', totp: 'all' })).toBe(true);
		expect(matches(ada, { q: 'lovelace', role: 'all', status: 'all', totp: 'all' })).toBe(true);
		expect(matches(ada, { q: 'grace', role: 'all', status: 'all', totp: 'all' })).toBe(false);
	});

	test('the id matches by PREFIX, never by substring', () => {
		// A UUID is hex, so a substring rule makes a search for a person named
		// "ada" — or "cafe", "dead", "fed" — return unrelated accounts whose id
		// happens to contain those characters, with no visible reason.
		const user = row({ id: 'cafe1234-0000-4000-8000-000000000001', email: 'x@example.org' });
		expect(matches(user, { q: 'cafe', role: 'all', status: 'all', totp: 'all' })).toBe(true);
		expect(matches(user, { q: '0000-4000', role: 'all', status: 'all', totp: 'all' })).toBe(false);
	});

	test('a null display name is skipped, not stringified', () => {
		expect(matches(row(), { q: 'null', role: 'all', status: 'all', totp: 'all' })).toBe(false);
	});
});

describe('filters', () => {
	test('the TOTP filter isolates exactly the accounts the banner counts', () => {
		// The banner says "N administrators cannot use the admin surface". If the
		// filter showed healthy administrators too, the number and the resulting
		// view would disagree and there would be no way to find the broken ones.
		const broken = row({ role: 'admin', totp_confirmed: false });
		const healthy = row({ role: 'admin', totp_confirmed: true });
		const member = row({ role: 'member', totp_confirmed: false });
		const only = { q: '', role: 'all', status: 'all', totp: 'missing' };

		expect(matches(broken, only)).toBe(true);
		expect(matches(healthy, only)).toBe(false);
		expect(matches(member, only)).toBe(false);
	});

	test('the status filter reads the displayed status, not the raw column', () => {
		const deleting = row({ status: 'disabled', deletion_stage: 'in_progress' });
		expect(matches(deleting, { q: '', role: 'all', status: 'deleting', totp: 'all' })).toBe(true);
		// ...and it is NOT counted as merely disabled, or the buckets double-count.
		expect(matches(deleting, { q: '', role: 'all', status: 'disabled', totp: 'all' })).toBe(false);
	});
});

describe('url parameters', () => {
	test('junk is rejected rather than obeyed', () => {
		// Never reaches SQL, but `sort` selects a comparator and `per` sizes a
		// slice: a hand-edited query string is as untrusted as a form.
		const params = readParams(
			new URL('http://x/admin?sort=DROP+TABLE&order=sideways&per=99999&role=root&status=nope')
		);
		expect(params.sort).toBe('joined');
		expect(params.order).toBe('desc');
		expect(params.per).toBe(PER_PAGE_CHOICES[1]);
		expect(params.role).toBe('all');
		expect(params.status).toBe('all');
	});

	test('page clamps to the pages that exist, and never below one', () => {
		expect(clampPage(99, 10, 25)).toBe(1);
		expect(clampPage(0, 10, 25)).toBe(1);
		expect(clampPage(2, 60, 25)).toBe(2);
		// An empty result set has no pages, and "Page 1 of 0" beats "Page 0 of 0".
		expect(clampPage(3, 0, 25)).toBe(1);
	});

	test('defaults are absent from the URL, so a shared link carries only intent', () => {
		const url = nextUrl(new URL('http://x/admin?role=admin'), { role: 'all' });
		expect(url.searchParams.has('role')).toBe(false);
	});

	test('changing a filter drops the page, but changing the sort keeps it', () => {
		// Staying on page 3 of a set that just shrank shows an empty table with no
		// explanation. Re-sorting does not change how many rows there are.
		const onPageThree = new URL('http://x/admin?page=3');
		expect(nextUrl(onPageThree, { q: 'ada' }).searchParams.has('page')).toBe(false);
		expect(nextUrl(onPageThree, { sort: 'email' }).searchParams.get('page')).toBe('3');
	});
});

describe('columns', () => {
	test('storage is sortable now that a sweep fills it', () => {
		// It was deliberately absent until the sweep existed: accepting
		// `?sort=storage` earlier would have sorted every row by a field that was
		// not there — silently, and identically for every account.
		expect(COLUMNS.some((c) => c.token === 'storage')).toBe(true);
		expect(readParams(new URL('http://x/admin?sort=storage')).sort).toBe('storage');
	});

	test('unmeasured accounts sort last by storage, in both directions', () => {
		// The whole point of null-means-unmeasured: an account nobody has walked
		// must not lead a "largest first" list, nor a "smallest first" one.
		const rows = [
			row({ id: 'a', usage: usage({ storage_bytes: null }) }),
			row({ id: 'b', usage: usage({ storage_bytes: 900 }) }),
			row({ id: 'c', usage: usage({ storage_bytes: 100 }) })
		];
		expect(sortRows(rows, 'storage', 'desc').map((r) => r.id)).toEqual(['b', 'c', 'a']);
		expect(sortRows(rows, 'storage', 'asc').map((r) => r.id)).toEqual(['c', 'b', 'a']);
	});

	test('every sortable column has a token and Actions does not', () => {
		for (const column of COLUMNS) {
			expect(column.sortable ? column.token.length > 0 : column.token === '').toBe(true);
		}
	});
});
