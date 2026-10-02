// Client (browser-mode) test setup.
//
// One browser context serves many test files, so `localStorage` survives from
// one file to the next. That matters because `#lib/stores/project.svelte`
// builds its store singleton at *import* time, and that constructor starts an
// unawaited `hydrate()` whenever it finds a resume pointer. A pointer left
// behind by an earlier file therefore makes the next file to import the module
// fire a draft request during module evaluation — before any `beforeEach` has
// installed a mock for it — which rejects with "Cannot destructure property
// 'data'" and fails the run while every test still passes.
//
// Setup files run before the test module is imported, so clearing here is early
// enough to be seen by that constructor.
localStorage.clear();
sessionStorage.clear();
