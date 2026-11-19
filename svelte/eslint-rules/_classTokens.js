// Shared helpers for lint rules that inspect Tailwind-style class tokens,
// wherever they appear: a template `class` attribute, a `cn(...)` call
// argument, or a template literal built from pieces. Rules import this
// instead of re-implementing variant-prefix and AST-visitor handling.

/**
 * Split `token` on `:` that sits outside a `[...]` arbitrary-value group,
 * and return the last segment (the utility itself, variant prefixes like
 * `md:focus-visible:` removed) with a leading `!` (Tailwind's important
 * marker) stripped.
 *
 * `utilityOf('md:focus-visible:!outline-none') === 'outline-none'`
 * `utilityOf('text-[length:var(--x)]') === 'text-[length:var(--x)]'`
 *
 * @param {string} token
 * @returns {string}
 */
export function utilityOf(token) {
	let depth = 0;
	let lastColon = -1;
	for (let i = 0; i < token.length; i++) {
		const char = token[i];
		if (char === '[') depth++;
		else if (char === ']') depth--;
		else if (char === ':' && depth === 0) lastColon = i;
	}
	const utility = lastColon === -1 ? token : token.slice(lastColon + 1);
	return utility.startsWith('!') ? utility.slice(1) : utility;
}

/**
 * Build an ESLint visitor object that finds class-token-shaped string
 * content — string `Literal`s, template-literal `TemplateElement`s (their
 * cooked value) and Svelte template `SvelteLiteral`s — splits each on
 * whitespace, and calls `onToken(node, token, utility)` for every token
 * found, where `utility` is `utilityOf(token)`.
 *
 * @param {(node: import('estree').Node, token: string, utility: string) => void} onToken
 * @returns {Record<string, (node: import('estree').Node) => void>}
 */
export function classTokenVisitors(onToken) {
	const visit = (node, value) => {
		if (typeof value !== 'string') return;
		for (const token of value.split(/\s+/).filter(Boolean)) {
			onToken(node, token, utilityOf(token));
		}
	};
	return {
		Literal(node) {
			visit(node, node.value);
		},
		TemplateElement(node) {
			visit(node, node.value.cooked);
		},
		SvelteLiteral(node) {
			visit(node, node.value);
		}
	};
}
