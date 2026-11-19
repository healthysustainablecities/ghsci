// `outline-none` removes the focus ring entirely, including in forced-colours
// mode where the browser's focus indicator cannot be redrawn with a custom
// style. `outline-hidden` (Tailwind's variant that keeps an outline for
// forced-colours users while hiding it otherwise) is the accessible
// replacement — see docs/architecture/18_FRONTEND_ARCHITECTURE.md §
// Accessibility.

import { classTokenVisitors } from './_classTokens.js';

/** @type {import('eslint').Rule.RuleModule} */
export default {
	meta: {
		type: 'problem',
		docs: { description: 'Disallow the outline-none utility; use outline-hidden instead' },
		messages: {
			outline: 'outline-none removes the focus outline in forced colours: use outline-hidden.'
		},
		schema: []
	},
	create(context) {
		return classTokenVisitors((node, token, utility) => {
			if (utility === 'outline-none') {
				context.report({ node, messageId: 'outline' });
			}
		});
	}
};
