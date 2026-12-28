// What an invitation row MEANS, kept out of the component so it can be tested, plus
// what both minting panels share (`rateLimitMessage`, `revocation`, `mailtoInvite`).

import { api } from '#lib/api/client.js';
import { problemMessage } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';
import type { ConfirmableAction } from '#lib/components/ui/confirm-dialog/confirmedAction.svelte.js';
import * as m from '#lib/paraglide/messages.js';

export type Invite = components['schemas']['InviteOut'];
/** What a single mint attempt reported, as returned by create/resend/convert.
 *  Narrower than the stored `delivery_state`: a response can never say
 *  `unknown`, which only exists for an attempt whose outcome was never
 *  recorded. */
export type DeliveryOutcome = components['schemas']['InviteIssued']['delivery'];

/** The GDPR anonymisation sentinel. Account deletion rewrites
 * `email_normalized` on the invitations addressed to the deleted account, so
 * this address is not a typo somebody can fix — every action on the row has to
 * be suppressed, and "Invite again" in particular would post it to an
 * `EmailStr` field and come back as a message about email format, which is
 * technically correct and completely unhelpful. */
const DELETED_PREFIX = 'deleted:';

export function isDeletedAccount(invite: Invite): boolean {
	return invite.email.startsWith(DELETED_PREFIX);
}

export function emailLabel(invite: Invite): string {
	return isDeletedAccount(invite) ? m.admin_invites_deleted_account() : invite.email;
}

type BadgeVariant = 'ok' | 'busy' | 'destructive' | 'outline';
export type InviteState = 'accepted' | 'revoked' | 'expired' | 'pending';

/** NOT named `state`: that name shadows the `$state` rune inside a component,
 * and every `$state(...)` there silently becomes a store subscription. */
export function inviteState(invite: Invite): InviteState {
	if (invite.accepted_at) return 'accepted';
	if (invite.revoked_at) return 'revoked';
	return new Date(invite.expires_at) < new Date() ? 'expired' : 'pending';
}

export const STATES: Record<InviteState, { label: () => string; variant: BadgeVariant }> = {
	accepted: { label: m.admin_invites_state_accepted, variant: 'ok' },
	pending: { label: m.admin_invites_state_pending, variant: 'busy' },
	expired: { label: m.admin_invites_state_expired, variant: 'outline' },
	revoked: { label: m.admin_invites_state_revoked, variant: 'destructive' }
};

export function isLive(invite: Invite): boolean {
	return !invite.accepted_at && !invite.revoked_at;
}

type DeliveryState = DeliveryOutcome | 'address_rejected' | 'not_attempted' | 'outcome_unknown';

/** What each outcome is called, and the sentence under it. `relay_sent` must not
 * overclaim: there is no bounce processing, so a message binned by a recipient's filter
 * looks like a read one. */
export const DELIVERY: Record<
	DeliveryState,
	{ label: () => string; hint: () => string; variant: BadgeVariant }
> = {
	manual: {
		label: m.admin_delivery_manual,
		hint: m.admin_delivery_manual_hint,
		variant: 'outline'
	},
	relay_sent: { label: m.admin_delivery_sent, hint: m.admin_delivery_sent_hint, variant: 'ok' },
	relay_failed: {
		label: m.admin_delivery_failed,
		hint: m.admin_delivery_failed_hint,
		variant: 'destructive'
	},
	address_rejected: {
		label: m.admin_delivery_rejected,
		hint: m.admin_delivery_rejected_hint,
		variant: 'destructive'
	},
	not_attempted: {
		label: m.admin_delivery_not_attempted,
		hint: m.admin_delivery_not_attempted_hint,
		variant: 'outline'
	},
	outcome_unknown: {
		label: m.admin_delivery_unknown,
		hint: m.admin_delivery_unknown_hint,
		variant: 'busy'
	}
};

/** What delivery did, for the CURRENT token.
 *
 * `unknown` is two different situations and `delivery_last_attempt_at` is what
 * separates them, which is why that field is on the wire: NULL means nothing
 * has been attempted (freshly created, freshly resent, or predating the
 * delivery columns), and non-null means an attempt was in flight when the
 * process stopped.
 *
 * A hard rejection at RCPT TO is the ONLY bounce signal a deployment without bounce
 * processing can ever get, so it is not folded into the generic failure. */
export function deliveryState(invite: Invite): DeliveryState {
	if (invite.delivery_state === 'unknown')
		return invite.delivery_last_attempt_at ? 'outcome_unknown' : 'not_attempted';
	if (invite.delivery_state === 'relay_failed' && invite.delivery_error === 'recipient_refused')
		return 'address_rejected';
	return invite.delivery_state;
}

/** The 429 of both minting panels, in words: the refusal is about TIME, not permission.
 * `null` for any other status, so a caller writes `rateLimitMessage(...) ?? problemMessage(...)`.
 */
export function rateLimitMessage(response: Response | undefined, refused: string): string | null {
	if (response?.status !== 429) return null;
	const minutes = Math.ceil(Number(response.headers.get('Retry-After')) / 60);
	if (!(minutes > 0)) return refused;
	const wait =
		minutes === 1 ? m.admin_invites_wait_one() : m.admin_invites_wait_many({ count: minutes });
	return `${refused} ${wait}`;
}

/** Revoking an invitation, as the table row and the issued-link panel both ask it. */
export function revocation(
	invite: { id: string; email: string; purpose: string },
	done: () => unknown
): ConfirmableAction {
	return {
		title: m.admin_invites_revoke_title({ email: invite.email }),
		description:
			invite.purpose === 'account_recovery'
				? m.admin_invites_revoke_recovery_description()
				: m.admin_invites_revoke_description(),
		confirmLabel: m.tokens_revoke(),
		run: async () => {
			const { error } = await api.DELETE('/api/v1/admin/invites/{invite_id}', {
				params: { path: { invite_id: invite.id } }
			});
			if (error) throw new Error(problemMessage(error, m.admin_invites_revoke_failed()));
			await done();
		}
	};
}

/** A `mailto:` the administrator can open in their own client.
 *
 * Duplicates the server's rendering deliberately: returning the composed body
 * from the API would put a second copy of the token on the wire, and this is
 * also the preview — what the administrator sees IS what they will send.
 *
 * In English whatever language the app is in: the language of the person invited is
 * not known, and the server's own message is in English.
 *
 * `encodeURIComponent` is load-bearing, not hygiene. The invite URL carries its
 * token in a FRAGMENT, and a bare `#` inside a `mailto:` ends the URL there —
 * the body would be truncated one character before the only part that matters.
 * The encoded body runs ~800 characters against a ~2000 ceiling, so no length
 * guard is added: it could not fire.
 */
export function mailtoInvite(
	recipient: { email: string; expiresAt: string; purpose?: string },
	url: string
): string {
	const recovery = recipient.purpose === 'account_recovery';
	const subject = recovery ? 'Recover your GHSCI account' : 'Your GHSCI invitation';
	const body = [
		recovery
			? 'You asked to recover your GHSCI account, or an administrator did so on your behalf.'
			: 'You have been invited to GHSCI.',
		'',
		recovery ? 'Use this link to set a new password:' : 'Use this link to set up your account:',
		'',
		url,
		'',
		// Kept word-for-word with `_render` in auth/mail.py: it is the same message.
		`The link expires ${new Date(recipient.expiresAt).toISOString().slice(0, 16).replace('T', ' ')} UTC. It can only be used once.`,
		'',
		'If you were not expecting this, you can ignore this message — nothing happens until the link is opened.',
		''
	].join('\n');
	return `mailto:${encodeURIComponent(recipient.email)}?subject=${encodeURIComponent(
		subject
	)}&body=${encodeURIComponent(body)}`;
}
