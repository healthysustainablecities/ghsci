// Per-route bundle weight, read from SvelteKit's own build output.
//
// The server manifest (`.svelte-kit/output/server/manifest-full.js`) lists every
// route with the nodes (layouts + page) it renders, and each node module exports
// `imports` and `stylesheets`: the files SvelteKit preloads for it. A route's
// initial graph is therefore what SvelteKit itself would load, for every route,
// with no node numbers kept here to go stale. Both files are SvelteKit internals,
// so a missing shape throws rather than reporting zero.
//
// Deferred features (dynamic imports reachable from that graph) are reported as
// the bytes each adds on activation, from Vite's client manifest.
//
// Usage: node scripts/profile-bundle.mjs [--root <svelte dir>] [--json | --output <file>]
import { brotliCompressSync, gzipSync } from 'node:zlib';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

function argument(name) {
	const index = process.argv.indexOf(name);
	if (index === -1) return null;
	const value = process.argv[index + 1];
	if (!value) throw new Error(`${name} requires a value`);
	return value;
}

const root = resolve(argument('--root') ?? resolve(import.meta.dirname, '..'));
const clientRoot = resolve(root, '.svelte-kit/output/client');
const vite = JSON.parse(readFileSync(resolve(clientRoot, '.vite/manifest.json'), 'utf8'));
const { manifest } = await import(
	pathToFileURL(resolve(root, '.svelte-kit/output/server/manifest-full.js')).href
);
if (!Array.isArray(manifest?.routes) || !Array.isArray(manifest?.nodes) || !manifest.client) {
	throw new Error(
		'SvelteKit server manifest has no routes/nodes/client: update profile-bundle.mjs'
	);
}

async function preloads(index) {
	const node = await manifest.nodes[index]();
	if (!Array.isArray(node?.imports)) {
		throw new Error(`SvelteKit node ${index} exports no imports list: update profile-bundle.mjs`);
	}
	return [...node.imports, ...(node.stylesheets ?? [])];
}

// Once per file: shared chunks sit in every route's closure, and Brotli at its
// default quality (11) re-run per route was most of this script's minute in CI.
const sizeCache = new Map();
function fileSizes(file) {
	let sizes = sizeCache.get(file);
	if (!sizes) {
		const bytes = readFileSync(resolve(clientRoot, file));
		sizes = {
			raw: bytes.byteLength,
			gzip: gzipSync(bytes, { level: 9 }).byteLength,
			brotli: brotliCompressSync(bytes).byteLength
		};
		sizeCache.set(file, sizes);
	}
	return sizes;
}

function metrics(files) {
	let raw = 0;
	let gzip = 0;
	let brotli = 0;
	for (const file of files) {
		const sizes = fileSizes(file);
		raw += sizes.raw;
		gzip += sizes.gzip;
		brotli += sizes.brotli;
	}
	return { files: files.size, raw, gzip, brotli };
}

const viteKeyByFile = new Map(Object.entries(vite).map(([key, entry]) => [entry.file, key]));
const appEntry = viteKeyByFile.get(manifest.client.app);

/** Every file a Vite manifest entry pulls in statically, itself included. */
function staticClosure(key, into = new Set()) {
	const entry = vite[key];
	if (!entry) throw new Error(`Missing Vite manifest entry: ${key}`);
	if (into.has(entry.file)) return into;
	into.add(entry.file);
	for (const css of entry.css ?? []) into.add(css);
	for (const imported of entry.imports ?? []) staticClosure(imported, into);
	return into;
}

function deferred(initial) {
	const entries = new Set();
	for (const file of initial) {
		const key = viteKeyByFile.get(file);
		// The app entry dynamically imports every route's node: route discovery,
		// not deferred work owned by the route being measured.
		if (!key || key === appEntry) continue;
		for (const dynamic of vite[key].dynamicImports ?? []) entries.add(dynamic);
	}
	return [...entries]
		.map((key) => {
			const added = new Set([...staticClosure(key)].filter((file) => !initial.has(file)));
			return { entry: vite[key].src ?? key, incremental: metrics(added) };
		})
		.sort((a, b) => b.incremental.brotli - a.incremental.brotli);
}

const routes = {};
for (const route of manifest.routes) {
	if (!route.page) continue;
	const nodes = [...route.page.layouts.filter((index) => index != null), route.page.leaf];
	const initial = new Set([...manifest.client.imports, ...manifest.client.stylesheets]);
	for (const index of nodes) for (const file of await preloads(index)) initial.add(file);
	routes[route.id] = { initial: metrics(initial), deferred: deferred(initial) };
}

function git(args) {
	try {
		// Quiet: the deploy box profiles a copy of svelte/ that is no checkout.
		return execFileSync('git', args, {
			cwd: root,
			encoding: 'utf8',
			stdio: ['ignore', 'pipe', 'ignore']
		}).trim();
	} catch {
		return null;
	}
}

const report = {
	schemaVersion: 3,
	commit: git(['rev-parse', 'HEAD']),
	node: process.version,
	client: metrics(
		new Set(Object.values(vite).flatMap((entry) => [entry.file, ...(entry.css ?? [])]))
	),
	routes
};

const output = argument('--output');
if (output) {
	writeFileSync(resolve(process.cwd(), output), `${JSON.stringify(report, null, 2)}\n`);
} else if (process.argv.includes('--json')) {
	process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
} else {
	console.log(`Frontend bundle profile (${report.commit?.slice(0, 12) ?? 'unknown commit'})`);
	console.log(`Node ${report.node}`);
	console.table(
		Object.fromEntries(
			Object.entries(routes).map(([id, route]) => [
				id,
				{
					'brotli KiB': (route.initial.brotli / 1024).toFixed(1),
					'gzip KiB': (route.initial.gzip / 1024).toFixed(1),
					files: route.initial.files,
					deferred: route.deferred.length
				}
			])
		)
	);
}
