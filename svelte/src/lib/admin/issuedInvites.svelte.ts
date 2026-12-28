// The links minted while this SPA has been open, shared by both admin panels.
//
// An invitation URL is a credential and the server keeps only its SHA-256, so
// the raw link exists exactly once: in the response to the request that minted it.
//
// NOTHING here is persisted. Not `sessionStorage`, not `localStorage`. A reload
// deliberately loses the links, which keeps the property the database already
// has — a stolen backup yields no usable invitation — and `Issue new link`
// rotates a fresh one for anything lost that way.

import { isLive, type DeliveryOutcome, type Invite } from '#lib/admin/inviteTable.js';

export type IssuedInvite = {
	id: string;
	email: string;
	role: 'member' | 'admin';
	url: string;
	expiresAt: string;
	issuedAt: number;
	delivery: DeliveryOutcome;
	/** `invite` or `account_recovery`. Carried because the prepared email says
	 *  something different for each, and getting it wrong tells somebody to set
	 *  up an account they already have. */
	purpose: string;
};

/** Newest kept. A bound on how many live credentials one page can be holding,
 *  and on how long the panel can grow while an administrator works a queue. */
const MAX_ENTRIES = 10;

/** How long a link stays recoverable from the panel — NOT how long the
 *  invitation is valid, which is `invite_ttl_s` (7 days) and untouched by this.
 *  The panel exists for "I just minted this, let me hand it over", and an hour
 *  covers that while cutting the window in which a shoulder-surfer, a screen
 *  share or a screenshot can catch a working token. */
const LIFETIME_MS = 60 * 60 * 1000;

class IssuedInvites {
	#entries = $state.raw<IssuedInvite[]>([]);
	/** Whose links these are. `undefined` means "not yet established" and does
	 *  NOT clear — only an actual change of identity does. */
	#identity: string | undefined = undefined;
	readonly #now: () => number;

	/** The clock is injectable so that a test can let the hour pass. */
	constructor(now: () => number = Date.now) {
		this.#now = now;
	}

	get list(): IssuedInvite[] {
		return this.#entries;
	}

	add(entry: IssuedInvite): void {
		// Same `id` replaces rather than appends: a rotation is the same
		// invitation with a new token, and showing both would offer a link that
		// the newer one has already killed.
		this.#entries = [entry, ...this.#entries.filter((held) => held.id !== entry.id)].slice(
			0,
			MAX_ENTRIES
		);
	}

	dismiss(id: string): void {
		this.#entries = this.#entries.filter((held) => held.id !== id);
	}

	clear(): void {
		this.#entries = [];
	}

	/** Drop anything whose hour is up, whose invitation has already expired, or
	 *  that the server now reports accepted or revoked — which only the invitations
	 *  list knows, so the expiry timer passes none. */
	prune(invites: Invite[] = []): void {
		const now = this.#now();
		const dead = invites.filter((invite) => !isLive(invite)).map((invite) => invite.id);
		this.#entries = this.#entries.filter(
			(held) => this.#alive(held, now) && !dead.includes(held.id)
		);
	}

	/** Clear if these links belong to somebody else. Called with the signed-in
	 *  account so a second administrator arriving in the same page session — a
	 *  re-login with no reload — never inherits the first one's credentials. */
	forIdentity(userId: string | undefined): void {
		if (this.#identity !== undefined && this.#identity !== userId) this.clear();
		this.#identity = userId;
	}

	#alive(entry: IssuedInvite, now: number): boolean {
		// `Date.parse`, not `new Date`: a number needs no instance, and an
		// unparseable timestamp yields NaN — every comparison against which is
		// false, so the entry is dropped. Fail-closed is the right default when
		// the thing being held is a credential.
		return now - entry.issuedAt < LIFETIME_MS && Date.parse(entry.expiresAt) > now;
	}
}

export const issuedInvites = new IssuedInvites();

/** For tests, which need a clock they control. */
export { IssuedInvites, LIFETIME_MS, MAX_ENTRIES };
