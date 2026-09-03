import { brotliCompressSync, gzipSync } from 'node:zlib';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { execFileSync } from 'node:child_process';

const root = resolve(import.meta.dirname, '..');
const manifestPath = resolve(root, '.svelte-kit/output/client/.vite/manifest.json');
const outputRoot = resolve(root, '.svelte-kit/output/client');
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));

// SvelteKit generates one client node per route/layout. Keep the route-to-node
// declaration explicit: a new route cannot silently enter a release baseline.
// Each node is verified against its generated source below, so route reordering
// fails loudly instead of attributing one page's bytes to another.
const routes = {
	home: { path: '/', nodes: [0, 6] },
	project_overview: { path: '/projects/[project_id]', nodes: [0, 4, 14] },
	analysis: { path: '/projects/[project_id]/analysis', nodes: [0, 4, 15] },
	data: { path: '/projects/[project_id]/data', nodes: [0, 4, 16] },
	settings_config: { path: '/projects/[project_id]/settings/config', nodes: [0, 4, 5, 17] },
	settings_gtfs: { path: '/projects/[project_id]/settings/gtfs', nodes: [0, 4, 5, 19] },
	settings_open_space: {
		path: '/projects/[project_id]/settings/open-space',
		nodes: [0, 4, 5, 23]
	}
};

const appEntry = '.svelte-kit/generated/client-optimized/app.js';

function generatedNodeKey(node) {
	return `.svelte-kit/generated/client-optimized/nodes/${node}.js`;
}

function generatedNodeSource(node) {
	return readFileSync(
		resolve(root, `.svelte-kit/generated/client-optimized/nodes/${node}.js`),
		'utf8'
	);
}

function expectedSourceFragment(routePath, node, isLeaf) {
	if (node === 0) return 'src/routes/+layout.svelte';
	if (node === 4) return 'src/routes/projects/[project_id]/+layout.svelte';
	if (node === 5) return 'src/routes/projects/[project_id]/settings/+layout.svelte';
	if (routePath === '/') return 'src/routes/+page.svelte';
	return `src/routes${routePath}/${isLeaf ? '+page.svelte' : '+layout.svelte'}`;
}

for (const route of Object.values(routes)) {
	const leaf = route.nodes.at(-1);
	for (const node of route.nodes) {
		const expected = expectedSourceFragment(route.path, node, node === leaf);
		if (!generatedNodeSource(node).includes(expected)) {
			throw new Error(
				`SvelteKit node ${node} no longer maps to ${expected}; update profile-bundle.mjs`
			);
		}
	}
}

function collectStaticEntries(seedKeys) {
	const visited = new Set();
	const visit = (key) => {
		if (visited.has(key)) return;
		const entry = manifest[key];
		if (!entry) throw new Error(`Missing Vite manifest entry: ${key}`);
		visited.add(key);
		for (const imported of entry.imports ?? []) visit(imported);
	};
	for (const key of seedKeys) visit(key);
	return visited;
}

function fileMetrics(files) {
	let raw = 0;
	let gzip = 0;
	let brotli = 0;
	for (const file of files) {
		const bytes = readFileSync(resolve(outputRoot, file));
		raw += bytes.byteLength;
		gzip += gzipSync(bytes, { level: 9 }).byteLength;
		brotli += brotliCompressSync(bytes).byteLength;
	}
	return { raw, gzip, brotli };
}

function emittedFiles(entries) {
	const files = new Set();
	for (const key of entries) {
		const entry = manifest[key];
		files.add(entry.file);
		for (const css of entry.css ?? []) files.add(css);
	}
	return files;
}

function routeMetrics(route) {
	const entries = collectStaticEntries([appEntry, ...route.nodes.map(generatedNodeKey)]);
	const files = emittedFiles(entries);
	const dynamicEntries = new Set();
	for (const key of entries) {
		const entry = manifest[key];
		// The app entry dynamically imports every SvelteKit route. Those are route
		// discovery entries, not deferred work owned by the route being measured.
		if (key !== appEntry) {
			for (const dynamic of entry.dynamicImports ?? []) dynamicEntries.add(dynamic);
		}
	}
	const deferred = [...dynamicEntries]
		.map((key) => {
			const activatedEntries = collectStaticEntries([key]);
			const activatedFiles = emittedFiles(activatedEntries);
			const incrementalFiles = new Set([...activatedFiles].filter((file) => !files.has(file)));
			return {
				entry: manifest[key].src ?? manifest[key].name ?? key,
				incremental: { files: incrementalFiles.size, ...fileMetrics(incrementalFiles) }
			};
		})
		.sort((a, b) => b.incremental.brotli - a.incremental.brotli);
	return {
		path: route.path,
		initial: { files: files.size, ...fileMetrics(files) },
		deferredEntryCount: dynamicEntries.size,
		deferred
	};
}

function git(args) {
	try {
		return execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim();
	} catch {
		return null;
	}
}

const report = {
	schemaVersion: 2,
	commit: git(['rev-parse', 'HEAD']),
	node: process.version,
	pinnedNode: readFileSync(resolve(root, '.node-version'), 'utf8').trim(),
	runtimeMatchesPin:
		Number.parseInt(process.versions.node, 10) ===
		Number.parseInt(readFileSync(resolve(root, '.node-version'), 'utf8').trim(), 10),
	build: {
		client: fileMetrics(
			Object.values(manifest)
				.flatMap((entry) => [entry.file, ...(entry.css ?? [])])
				.filter((file, index, all) => all.indexOf(file) === index)
		)
	},
	routes: Object.fromEntries(
		Object.entries(routes).map(([name, route]) => [name, routeMetrics(route)])
	)
};

const outputIndex = process.argv.indexOf('--output');
if (outputIndex !== -1) {
	const target = process.argv[outputIndex + 1];
	if (!target) throw new Error('--output requires a path');
	writeFileSync(resolve(process.cwd(), target), `${JSON.stringify(report, null, 2)}\n`);
} else if (process.argv.includes('--json')) {
	process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
} else {
	console.log(`Frontend bundle profile (${report.commit?.slice(0, 12) ?? 'unknown commit'})`);
	console.log(`Node ${report.node}; repository pin ${report.pinnedNode}`);
	console.table(
		Object.fromEntries(
			Object.entries(report.routes).map(([name, route]) => [
				name,
				{
					'raw KiB': (route.initial.raw / 1024).toFixed(1),
					'gzip KiB': (route.initial.gzip / 1024).toFixed(1),
					'brotli KiB': (route.initial.brotli / 1024).toFixed(1),
					files: route.initial.files,
					'deferred entries': route.deferredEntryCount
				}
			])
		)
	);
}
