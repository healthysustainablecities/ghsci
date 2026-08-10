// The administration console's table logic, kept out of the component so it is
// testable without rendering and so the sort rules live in exactly one place.
//
// The user list arrives WHOLE in one response — the server has no `q`, `sort`
// or `offset` — so searching, sorting and paging all happen here. That is the
// only shape that can sort on project counts, which live in a different
// database file from the accounts and cannot be reached by any ORDER BY.

export type UserUsage = {
	projects_owned: number | null;
	workflow_runs: number | null;
	last_run_at: string | null;
	storage_bytes: number | null;
	storage_measured_at: string | null;
};

export type UserRow = {
	id: string;
	email: string;
	display_name: string | null;
	role: string;
	status: string;
	email_verified: boolean;
	created_at: string;
	last_login_at: string | null;
	totp_confirmed: boolean;
	deletion_stage: string | null;
	usage: UserUsage;
};

export type UserSummary = {
	total: number;
	total_new_30d: number;
	active: number;
	disabled: number;
	deleting: number;
	deletion_failed: number;
	admins: number;
	admins_without_totp: number;
	projects_owned: number | null;
	projects_unattributed: number | null;
	storage_bytes: number | null;
	storage_measured_at: string | null;
};

/** The single value the Status pill, the status filter and the Status sort all
 * read, so those three cannot disagree. Deletion wins over `status`: a frozen
 * account is `disabled` in the identity table, but "Deleting" is what an
 * administrator needs to see. Mirrors `display_status` in `admin_usage.py`. */
export function displayStatus(row: UserRow): string {
	if (row.deletion_stage === null) return row.status;
	return row.deletion_stage === 'failed' ? 'deletion_failed' : 'deleting';
}

export const STATUS_LABELS: Record<string, string> = {
	active: 'Active',
	disabled: 'Disabled',
	deleting: 'Deleting',
	deletion_failed: 'Deletion failed'
};

type Column = {
	/** Stable key for `{#each}` and for the responsive class pairing. */
	key: string;
	/** What appears in the URL. One vocabulary, so a bookmarked `?sort=` keeps working. */
	token: string;
	label: string;
	sortable: boolean;
	/** Right-aligned numerics read better against their header. */
	numeric?: boolean;
	/** Tailwind visibility. Empty means always visible. A hidden column's sort
	 * header hides with it, but the SORT ITSELF persists — see `sortNotice`. */
	responsive?: string;
};

// Ten columns. Storage sorts on a value that is null until a sweep has run, and
// nulls sink in both directions — an unmeasured account is not the smallest.
export const COLUMNS: Column[] = [
	{ key: 'account', token: 'email', label: 'Account', sortable: true },
	{ key: 'role', token: 'role', label: 'Role', sortable: true },
	{ key: 'status', token: 'status', label: 'Status', sortable: true },
	{
		key: 'projects',
		token: 'projects',
		label: 'Projects',
		sortable: true,
		numeric: true,
		responsive: 'hidden md:table-cell'
	},
	{
		key: 'runs',
		token: 'runs',
		label: 'Runs',
		sortable: true,
		numeric: true,
		responsive: 'hidden lg:table-cell'
	},
	{
		key: 'storage',
		token: 'storage',
		label: 'Storage',
		sortable: true,
		numeric: true,
		responsive: 'hidden lg:table-cell'
	},
	{
		key: 'last_login',
		token: 'last_login',
		label: 'Last login',
		sortable: true,
		responsive: 'hidden md:table-cell'
	},
	{
		key: 'last_run',
		token: 'last_run',
		label: 'Last run',
		sortable: true,
		responsive: 'hidden xl:table-cell'
	},
	{
		key: 'joined',
		token: 'joined',
		label: 'Joined',
		sortable: true,
		responsive: 'hidden xl:table-cell'
	},
	{ key: 'actions', token: '', label: 'Actions', sortable: false }
];

export const SORT_TOKENS = COLUMNS.filter((c) => c.sortable).map((c) => c.token);
export const PER_PAGE_CHOICES = [25, 50, 100];
export const DEFAULT_SORT = 'joined';
export const DEFAULT_ORDER = 'desc';

/** Sort keys, one per sortable column. `null` is always LAST, in both
 * directions: an unmeasured account is not "the smallest". */
const SORT_KEYS: Record<string, (row: UserRow) => string | number | null> = {
	email: (r) => r.email,
	role: (r) => r.role,
	status: (r) => displayStatus(r),
	projects: (r) => r.usage.projects_owned,
	runs: (r) => r.usage.workflow_runs,
	storage: (r) => r.usage.storage_bytes,
	last_login: (r) => r.last_login_at,
	last_run: (r) => r.usage.last_run_at,
	joined: (r) => r.created_at
};

export function sortRows(rows: UserRow[], sort: string, order: string): UserRow[] {
	const key = SORT_KEYS[sort] ?? SORT_KEYS[DEFAULT_SORT];
	const sign = order === 'asc' ? 1 : -1;
	return [...rows].sort((x, y) => {
		const a = key(x);
		const b = key(y);
		// Nulls sink in BOTH directions, so the sign flip below never applies to
		// them: "not measured" is not a small value, and reversing the sort must
		// not float every unmeasured account to the top.
		if (a === null || b === null) {
			if (a === null && b === null) return x.id.localeCompare(y.id);
			return a === null ? 1 : -1;
		}
		const result =
			typeof a === 'number' && typeof b === 'number'
				? a - b
				: String(a).localeCompare(String(b), undefined, { sensitivity: 'base' });
		// Ties break on id, so re-sorting is stable and rows never shuffle.
		return result === 0 ? x.id.localeCompare(y.id) : result * sign;
	});
}

export type Filters = {
	q: string;
	role: string;
	status: string;
	totp: string;
};

/** Case-insensitive substring over email and display name, plus a PREFIX match
 * on the id. Substring on a UUID would make a search for "ada", "cafe", "dead"
 * or "fed" return unrelated accounts whose hex happens to contain them; the id
 * is matchable at all because it is how an administrator maps an opaque
 * journald audit line back to a person. */
export function matches(row: UserRow, filters: Filters): boolean {
	if (filters.role !== 'all' && row.role !== filters.role) return false;
	if (filters.status !== 'all' && displayStatus(row) !== filters.status) return false;
	// Not "administrators", but "administrators `require_admin` refuses on every
	// admin route" — the banner's number and this view have to agree.
	if (filters.totp === 'missing' && !(row.role === 'admin' && !row.totp_confirmed)) {
		return false;
	}
	const q = filters.q.trim().toLowerCase();
	if (!q) return true;
	return (
		row.email.toLowerCase().includes(q) ||
		(row.display_name ?? '').toLowerCase().includes(q) ||
		row.id.toLowerCase().startsWith(q)
	);
}

// --- URL parameters ---------------------------------------------------
//
// Every one of these is user input even though it never reaches SQL: a
// bookmarked or hand-edited query string is exactly as untrusted as a form.

function oneOf(value: string | null, allowed: string[], fallback: string): string {
	return value !== null && allowed.includes(value) ? value : fallback;
}

export type TableParams = Filters & {
	sort: string;
	order: string;
	page: number;
	per: number;
};

export function readParams(url: URL): TableParams {
	const p = url.searchParams;
	const per = Number(p.get('per'));
	return {
		q: p.get('q') ?? '',
		role: oneOf(p.get('role'), ['all', 'admin', 'member'], 'all'),
		status: oneOf(
			p.get('status'),
			['all', 'active', 'disabled', 'deleting', 'deletion_failed'],
			'all'
		),
		totp: oneOf(p.get('totp'), ['all', 'missing'], 'all'),
		sort: oneOf(p.get('sort'), SORT_TOKENS, DEFAULT_SORT),
		order: oneOf(p.get('order'), ['asc', 'desc'], DEFAULT_ORDER),
		page: Math.max(1, Math.floor(Number(p.get('page'))) || 1),
		per: PER_PAGE_CHOICES.includes(per) ? per : PER_PAGE_CHOICES[1]
	};
}

/** Clamped against the FILTERED count, and never below 1 — an empty result set
 * has zero pages, and "Page 1 of 0" beats "Page 0 of 0". */
export function pageCount(matching: number, per: number): number {
	return Math.max(1, Math.ceil(matching / per));
}

export function clampPage(page: number, matching: number, per: number): number {
	return Math.min(Math.max(1, page), pageCount(matching, per));
}

/** The URL a control writes. Filter changes reset to page 1: staying on page 3
 * of a set that just shrank shows an empty table with no explanation. */
export function nextUrl(url: URL, patch: Partial<TableParams>): URL {
	const next = new URL(url);
	const resets = ['q', 'role', 'status', 'totp', 'per'];
	for (const [key, value] of Object.entries(patch)) {
		const text = String(value);
		const isDefault =
			(key === 'q' && text === '') ||
			(['role', 'status', 'totp'].includes(key) && text === 'all') ||
			(key === 'sort' && text === DEFAULT_SORT) ||
			(key === 'order' && text === DEFAULT_ORDER) ||
			(key === 'page' && text === '1') ||
			(key === 'per' && Number(value) === PER_PAGE_CHOICES[1]);
		// Defaults are absent rather than spelled out, so a shared link carries
		// only what the sender actually changed.
		if (isDefault) next.searchParams.delete(key);
		else next.searchParams.set(key, text);
	}
	if (Object.keys(patch).some((key) => resets.includes(key))) {
		next.searchParams.delete('page');
	}
	return next;
}
