// What the map has painted, read off its canvas: where a place is drawn, and which of
// the legend's classes is painted there.
import type { Page } from '@playwright/test';
import { MAP_FIT } from '../../../src/lib/components/map/mapCamera';
import { STUDY_AREA } from './artifact-fixtures';
import { expect } from './fixtures';

export type Point = { x: number; y: number };

/** Where the map draws a lng/lat on the page. The map frames the study area as
 *  `BaseMap` fits it (`MAP_FIT`) and stays there, so the camera is known without
 *  reading it: Web Mercator, 512-px world tiles. */
export async function projector(page: Page): Promise<(lngLat: [number, number]) => Point> {
	await expect(page.getByTestId('results-legend')).toBeVisible();
	const box = (await page.locator('canvas.maplibregl-canvas').boundingBox())!;
	const mercator = ([lng, lat]: [number, number]) => [
		(lng + 180) / 360,
		0.5 - Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360)) / (2 * Math.PI)
	];
	const ring = STUDY_AREA.coordinates[0] as [number, number][];
	const [west, north] = mercator(ring[3]);
	const [east, south] = mercator(ring[1]);
	const scale = Math.min(
		(box.width - 2 * MAP_FIT.padding) / (east - west),
		(box.height - 2 * MAP_FIT.padding) / (south - north),
		512 * 2 ** MAP_FIT.maxZoom
	);
	return (lngLat) => {
		const [x, y] = mercator(lngLat);
		return {
			x: box.x + box.width / 2 + (x - (west + east) / 2) * scale,
			y: box.y + box.height / 2 + (y - (north + south) / 2) * scale
		};
	};
}

/** The legend's class colours, first class first, once it keys `metric`. */
export async function legendColours(page: Page, metric: string): Promise<string[]> {
	const table = page
		.getByTestId('results-legend')
		.getByRole('table', { name: `${metric} by class` });
	await expect(table).toBeAttached();
	return table.evaluate((element) =>
		[...element.querySelectorAll('tbody tr span[style]')].map(
			(swatch) => getComputedStyle(swatch).backgroundColor
		)
	);
}

/** The map's last frame at each point: premultiplied RGBA, as WebGL reads it. */
export function pixelsAt(page: Page, points: Point[], radius = 0): Promise<number[][]> {
	return page.evaluate(
		({ points, radius }) => {
			const canvas = document.querySelector<HTMLCanvasElement>('canvas.maplibregl-canvas')!;
			const gl = canvas.getContext('webgl2')!;
			const rect = canvas.getBoundingClientRect();
			const scale = canvas.width / rect.width;
			const pixel = new Uint8Array(4);
			return points.flatMap(({ x, y }) => {
				const out: number[][] = [];
				for (let dx = -radius; dx <= radius; dx += 1)
					for (let dy = -radius; dy <= radius; dy += 1) {
						gl.readPixels(
							Math.round((x - rect.left) * scale) + dx,
							Math.round(canvas.height - (y - rect.top) * scale) + dy,
							1,
							1,
							gl.RGBA,
							gl.UNSIGNED_BYTE,
							pixel
						);
						out.push([...pixel]);
					}
				return out;
			});
		},
		{ points, radius }
	);
}

/** The legend class painted at each point: the swatch the pixel's colour
 *  (un-premultiplied) matches to within the blend's rounding, `null` where
 *  nothing is painted and -1 for a colour no class has. */
export async function classesAt(page: Page, points: Point[], swatches: string[]) {
	const rgb = swatches.map((swatch) => swatch.match(/\d+/g)!.map(Number));
	return (await pixelsAt(page, points)).map(([r, g, b, a]) => {
		if (a === 0) return null;
		const colour = [r, g, b].map((c) => (c * 255) / a);
		return rgb.findIndex((swatch) => swatch.every((c, k) => Math.abs(c - colour[k]) <= 3));
	});
}

/** Keep the map's last frame readable: WebGL clears its drawing buffer once a frame
 *  is composited unless asked to preserve it. Test-only; the app never reads pixels. */
export async function preserveDrawing(page: Page): Promise<void> {
	await page.addInitScript(() => {
		const getContext = HTMLCanvasElement.prototype.getContext;
		HTMLCanvasElement.prototype.getContext = function (
			this: HTMLCanvasElement,
			type: string,
			attributes?: Record<string, unknown>
		) {
			const preserve = type === 'webgl' || type === 'webgl2';
			return getContext.call(
				this,
				type,
				preserve ? { ...attributes, preserveDrawingBuffer: true } : attributes
			);
		} as typeof getContext;
	});
}
