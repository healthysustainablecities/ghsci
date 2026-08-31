/* Pre-paint theme boot. Resolves the stored appearance BEFORE the stylesheet
   parses, so a light-preference user never sees the dark shell flash.

   It is an external file, not an inline <script>, because the app's CSP is
   `script-src 'self'` in hash mode: SvelteKit only hashes its own bootstrap, so
   a hand-authored inline script in app.html would be blocked. Do not inline it.

   KEEP IN SYNC with src/lib/stores/theme.svelte.ts — same key, same values, same
   JSON encoding (the store writes through JSON.stringify, so the stored string
   carries quotes). Never throws: a pre-paint guard must not block the document. */
(function () {
	var mode = null;
	try {
		mode = JSON.parse(localStorage.getItem('ghsci_theme'));
	} catch {
		/* absent, unreadable, or storage blocked — fall through to light */
	}
	/* Default is light: the OS preference applies only under an explicit `system`. */
	if (mode !== 'dark' && mode !== 'system') mode = 'light';
	var dark = mode === 'dark' || (mode === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches);
	document.documentElement.classList.toggle('dark', dark);
	/* Tells the UA how to paint the canvas, scrollbars and form controls from the
	   very first frame — the class alone only takes effect once CSS has loaded. */
	document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
})();
