// The main-landmark-in-shell-only lint rule
// (eslint-rules/main-landmark-in-shell-only.js): run with `node --test
// 'scripts/*.test.mjs'`, as CI does.
import { RuleTester } from 'eslint';
import svelteParser from 'svelte-eslint-parser';
import mainLandmarkInShellOnly from '../eslint-rules/main-landmark-in-shell-only.js';

const tester = new RuleTester({ languageOptions: { parser: svelteParser } });

tester.run('main-landmark-in-shell-only', mainLandmarkInShellOnly, {
	valid: [
		{ code: '<main>x</main>', filename: '/x/src/routes/+layout.svelte' },
		{ code: '<main>x</main>', filename: '/x/src/routes/(auth)/+layout.svelte' },
		{
			code: '<div>x</div>',
			filename: '/x/src/lib/components/project/ProjectSelector.svelte'
		},
		{
			// A dynamic role is not statically known to be "main".
			code: '<div role={value}>x</div>',
			filename: '/x/src/lib/components/project/ProjectSelector.svelte'
		},
		{
			code: '<div role="main">x</div>',
			filename: '/x/src/routes/+layout.svelte'
		}
	],
	invalid: [
		{
			code: '<main>x</main>',
			filename: '/x/src/lib/components/project/ProjectSelector.svelte',
			errors: [{ messageId: 'main' }]
		},
		{
			// A static role="main" is just as much a duplicate landmark as a second
			// <main>, once it is mounted inside the shell layout's own <main>.
			code: '<div role="main">x</div>',
			filename: '/x/src/lib/components/project/ProjectSelector.svelte',
			errors: [{ messageId: 'main' }]
		}
	]
});
