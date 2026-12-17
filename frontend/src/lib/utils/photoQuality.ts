import type { PhotoRole } from './photoRoles';
import { originalPhoto } from './validateCaptureImage';

export type Warning = 'light' | 'blur' | 'small' | 'blocked' | 'duplicate' | 'unreadable';
type Sample = { light: boolean; blur: boolean; blocked: boolean; small: boolean; fine: boolean };
const samples = new WeakMap<File, Promise<Sample>>();
const hashes = new WeakMap<File, Promise<string>>();
export function measure(data: Uint8ClampedArray, side: number, shortEdge: number): Sample {
	let luma = 0,
		edges = 0,
		fine = 0,
		flat = 0;
	const levels = new Float32Array(side * side);
	for (let i = 0; i < levels.length; i++) {
		const j = i * 4;
		const value = 0.299 * data[j] + 0.587 * data[j + 1] + 0.114 * data[j + 2];
		levels[i] = value;
		luma += value;
	}
	// A dark or bright featureless patch can hide the marking in a detail view.
	const cell = side / 4;
	for (let y = 0; y < side; y += cell)
		for (let x = 0; x < side; x += cell) {
			let min = 255,
				max = 0;
			for (let row = y; row < y + cell; row++)
				for (let col = x; col < x + cell; col++) {
					const i = row * side + col;
					min = Math.min(min, levels[i]);
					max = Math.max(max, levels[i]);
					if (row > 0 && row < side - 1 && col > 0 && col < side - 1) {
						const horizontal = Math.abs(2 * levels[i] - levels[i - 1] - levels[i + 1]);
						const vertical = Math.abs(2 * levels[i] - levels[i - side] - levels[i + side]);
						if (horizontal + vertical > 40) edges++;
						if (horizontal > 100 && vertical > 100) fine++;
					}
				}
			if (max - min < 15 && (max < 35 || min > 220)) flat++;
		}
	return {
		light: luma / levels.length < 48,
		blur: edges < levels.length * 0.004,
		blocked: flat >= 4 && flat < 16,
		small: shortEdge < 600,
		fine: fine > levels.length * 0.08,
	};
}
async function inspect(file: File) {
	const url = URL.createObjectURL(file);
	try {
		const image = new Image();
		image.src = url;
		await image.decode();
		const canvas = document.createElement('canvas');
		const side = 192;
		canvas.width = canvas.height = side;
		const ctx = canvas.getContext('2d');
		if (!ctx) throw new Error('No preview');
		ctx.drawImage(image, 0, 0, side, side);
		return measure(
			ctx.getImageData(0, 0, side, side).data,
			side,
			Math.min(image.naturalWidth, image.naturalHeight)
		);
	} finally {
		URL.revokeObjectURL(url);
	}
}

async function digest(file: File) {
	const existing = hashes.get(file);
	if (existing) return existing;
	const result = file
		.arrayBuffer()
		.then((bytes) => crypto.subtle.digest('SHA-256', bytes))
		.then((bytes) => Array.from(new Uint8Array(bytes)).join('.'));
	hashes.set(file, result);
	return result;
}
async function same(a: File, b: File) {
	if (a === b) return true;
	if (a.size !== b.size) return false;
	if (globalThis.crypto?.subtle) return (await digest(a)) === (await digest(b));
	const first = new Uint8Array(await a.arrayBuffer());
	const second = new Uint8Array(await b.arrayBuffer());
	return first.every((v, i) => v === second[i]);
}
export async function inspectViews(
	files: readonly File[],
	role: readonly PhotoRole[],
	signal: AbortSignal
) {
	const warnings: { index: number; reason: Warning }[] = [];
	const sources = files.map(originalPhoto);
	for (const [index, file] of files.entries()) {
		if (signal.aborted) break;
		const report = (reason: Warning) => warnings.push({ index, reason });
		try {
			for (let previous = 0; previous < index; previous++) {
				if (signal.aborted) return [];
				if (await same(sources[previous], sources[index])) {
					report('duplicate');
					break;
				}
			}
			const pending = samples.get(file) ?? inspect(file);
			samples.set(file, pending);
			const sample = await pending;
			if (sample.light) report('light');
			if (sample.blur) report('blur');
			if (sample.blocked) report('blocked');
			if (['nameplate', 'label', 'serial'].includes(role[index]) && (sample.small || sample.fine))
				report('small');
		} catch {
			report('unreadable');
		}
	}
	return warnings;
}
