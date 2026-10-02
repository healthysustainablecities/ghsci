// Serves `build/` the way nginx does in production (deploy/nginx/ghsci-app.conf):
// files by path, a missing `/_app/` asset is a 404, and any other path gets the
// SPA shell. The deterministic e2e tier runs against this, so it exercises the
// artifact that ships, meta CSP included, rather than Vite's dev server or
// `vite preview`, which renders the shell through SvelteKit's server instead.
//
// Usage: node scripts/serve-build.mjs <port>
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../build/', import.meta.url));
const port = Number(process.argv[2]);
const types = {
	'.html': 'text/html; charset=utf-8',
	'.js': 'text/javascript',
	'.css': 'text/css',
	'.json': 'application/json',
	'.svg': 'image/svg+xml',
	'.png': 'image/png',
	'.ico': 'image/x-icon',
	'.woff2': 'font/woff2',
	'.webmanifest': 'application/manifest+json',
	'.txt': 'text/plain'
};

async function read(path) {
	try {
		return await readFile(path);
	} catch {
		return null;
	}
}

createServer(async (request, response) => {
	const pathname = normalize(decodeURIComponent(new URL(request.url, 'http://x').pathname));
	let file = join(root, pathname);
	let body = file.startsWith(root) ? await read(file) : null;
	if (!body && !pathname.startsWith('/_app/')) {
		file = join(root, 'index.html');
		body = await read(file);
	}
	if (!body) {
		response.writeHead(404).end();
		return;
	}
	response.writeHead(200, {
		'content-type': types[extname(file)] ?? 'application/octet-stream',
		'x-content-type-options': 'nosniff'
	});
	response.end(body);
}).listen(port, '127.0.0.1');
