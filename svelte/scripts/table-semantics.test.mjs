// The table-semantics lint rule (eslint-rules/table-semantics.js): run with
// `node --test 'scripts/*.test.mjs'`, as CI does.
import { RuleTester } from 'eslint';
import svelteParser from 'svelte-eslint-parser';
import tableSemantics from '../eslint-rules/table-semantics.js';

const tester = new RuleTester({ languageOptions: { parser: svelteParser } });

tester.run('table-semantics', tableSemantics, {
	valid: [
		'<table aria-label="x"><tr><th scope="col">a</th></tr></table>',
		'<table><caption>c</caption><tr><th scope={s}>a</th></tr></table>',
		'<table aria-labelledby="h"></table>',
		'<table aria-label="x"><tr><th {scope}>a</th></tr></table>'
	],
	invalid: [
		{
			code: '<table><tr><th>a</th></tr></table>',
			errors: [{ messageId: 'name' }, { messageId: 'scope' }]
		},
		{
			code: '<table aria-label="x"><tr><th>a</th></tr></table>',
			errors: [{ messageId: 'scope' }]
		},
		{
			// The visitor is `SvelteElement`, not a fixed ancestor shape, so a <th> an
			// {#each} block renders straight into (no wrapping <tr>) is still caught.
			code: '<table aria-label="x">{#each r as c}<th>{c}</th>{/each}</table>',
			errors: [{ messageId: 'scope' }]
		}
	]
});
