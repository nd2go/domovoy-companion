import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import { analyzePhotos, confirmItems, selectLocation, submitItems } from './helpers/scan';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import { measure } from '../../src/lib/utils/photoQuality';

const input = fileURLToPath(
	new URL('../../../tests/assets/single_item_single_image.jpg', import.meta.url)
);
test('contrast, blocked sections and lighting are independent', () => {
	const size = 192;
	function sample(fn: (x: number, y: number) => number) {
		const raw = Uint8ClampedArray.from({ length: 4 * size * size }, (_, i) =>
			fn(Math.floor(i / 4) % size, Math.floor(i / (4 * size)))
		);
		return measure(raw, size, 1200);
	}
	const sharp = (x: number, y: number) => ((Math.floor(x / 9) + Math.floor(y / 9)) % 2 ? 70 : 190);
	expect(sample((x, y) => ((x + y) % 2 ? 0 : 255)).fine).toBe(true);
	expect(sample(sharp)).toEqual({
		light: false,
		blur: false,
		small: false,
		blocked: false,
		fine: false,
	});
	expect(sample(() => 15)).toMatchObject({ light: true, blur: true });
	expect(sample((x, y) => (x < size / 4 ? 0 : sharp(x, y)))).toMatchObject({
		light: false,
		blocked: true,
	});
	expect(sample((x) => x + 20)).toMatchObject({ blur: true });
});

test('one crop request preserves the original and a manual model @mobile', async ({
	page,
	api,
}) => {
	api.recoverable = true;
	const source = readFileSync(input);
	const calls: Buffer[] = [];
	let saved: unknown;
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Fan'])));
	api.on('POST', '/api/tools/vision/correct', (req) => {
		calls.push(req.postDataBuffer()!);
		return json({
			items: [
				{
					name: 'Proposed fan',
					quantity: 7,
					model_number: 'Other',
					serial_number: 'SN-123',
					inventory_suggestion: {
						category: 'Footwear',
						category_id: 'footwear',
						revision: 0,
						source_note: 'EU 42',
						properties: [{ key: 'size', label: 'Size', value: '42', evidence: 'label' }],
					},
				},
			],
		});
	});
	api.on('POST', /\/drafts\/[^/]+\/save$/, (req) => {
		const body = req.postDataJSON();
		saved = body;
		return json({ ...body, complete: true, rows: [{ status: 'saved', entity_id: 'fan' }] });
	});
	await selectLocation(page);
	await page.locator('input[type="file"]').first().setInputFiles(input);
	await analyzePhotos(page);
	const button = (name: string) => page.getByRole('button', { name, exact: true });
	await page.locator('#review-name').fill('My fan');
	await button('Extended Fields').click();
	await page.locator('#review-model').fill('Manual model');
	await button('Edit thumbnail image').click();
	await button('Rotate 90° right').click();
	await button('Save Thumbnail').click();
	expect(calls).toHaveLength(0);
	await page.getByText('Recheck one photo', { exact: true }).click();
	await button('Read crop only').click();
	await expect(page.getByText(/SN-123/)).toBeVisible();
	await expect(page.getByText('Size · 42')).toBeVisible();
	expect(calls).toHaveLength(1);
	expect(calls[0].toString('latin1').match(/filename="/g)).toHaveLength(1);
	expect(calls[0].includes('filename="crop.jpg"')).toBe(true);
	expect(calls[0].includes('name="detail_only"')).toBe(true);
	expect(calls[0].includes(source)).toBe(false);
	await expect(page.locator('#review-name')).toHaveValue('My fan');
	await expect(page.locator('#review-model')).toHaveValue('Manual model');
	await button('Use Serial number').click();
	await page.getByRole('button', { name: /Attached Photos/ }).click();
	const download = page.waitForEvent('download');
	await button('Download original 1').click();
	expect(readFileSync(await (await download).path())).toEqual(source);
	await confirmItems(page, 1);
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	expect(saved).toMatchObject({
		items: [{ name: 'My fan', quantity: 1, model_number: 'Manual model', serial_number: 'SN-123' }],
	});
	expect(calls).toHaveLength(1);
});

test('the owner can remove a repeated upload and accept low quality', async ({ page, api }) => {
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Lamp'])));
	await selectLocation(page);
	const sample = await page.evaluate(() => {
		const canvas = document.createElement('canvas');
		canvas.height = canvas.width = 160;
		const ctx = canvas.getContext('2d')!;
		ctx.fillStyle = '#111';
		ctx.fillRect(0, 0, 160, 160);
		return canvas.toDataURL('image/png').split(',')[1];
	});
	const upload = page.locator('input[type="file"]').first();
	const file = { name: 'detail.png', mimeType: 'image/png', buffer: Buffer.from(sample, 'base64') };
	await upload.setInputFiles(file);
	await analyzePhotos(page);
	await expect(page.getByText(/Low light/)).toBeVisible();
	await page.getByRole('button', { name: /Attached Photos/ }).click();
	await page.getByLabel('Role 1', { exact: true }).selectOption('label');
	await expect(page.getByText(/Text may be too small/)).toBeVisible();
	await upload.setInputFiles({ ...file, name: 'another.png' });
	await expect(page.getByText(/Repeated file/)).toBeVisible();
	await page.getByRole('button', { name: 'Remove repeat' }).click();
	await expect(page.getByText(/Repeated file/)).toHaveCount(0);
	await page.getByRole('button', { name: 'Keep image quality as is' }).click();
	await expect(page.getByText(/Low light/)).toHaveCount(0);
	await confirmItems(page, 1);
	await expect(page).toHaveURL(/\/summary$/);
});

test('a later view can be read on its own without changing the cover', async ({ page, api }) => {
	api.recoverable = true;
	const added = fileURLToPath(
		new URL('../../../tests/assets/single_item_multi_image_2.jpg', import.meta.url)
	);
	const calls: Buffer[] = [];
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Fan'])));
	api.on('POST', '/api/tools/vision/correct', (req) => {
		calls.push(req.postDataBuffer()!);
		return json({ items: [{ name: 'Another name', quantity: 1, serial_number: 'SN-123' }] });
	});
	await selectLocation(page);
	await page.locator('input[type="file"]').first().setInputFiles(input);
	await analyzePhotos(page);
	await page.getByRole('button', { name: /Attached Photos/ }).click();
	await page.getByRole('button', { name: 'Cover 1', exact: true }).click();
	await page.locator('input[type="file"]').first().setInputFiles(added);
	await expect(page.getByLabel('Role 2', { exact: true })).toBeVisible();
	await page.getByLabel('Role 2', { exact: true }).selectOption('overview');
	await page.getByText('Recheck one photo', { exact: true }).click();
	await page.getByRole('button', { name: 'Read photo 2' }).click();
	await expect(page.getByText(/SN-123/)).toBeVisible();
	expect(calls).toHaveLength(1);
	expect(calls[0].includes(readFileSync(input))).toBe(false);
	expect(calls[0].includes(readFileSync(added))).toBe(true);
	await expect(page.getByRole('button', { name: 'Cover 1', exact: true })).toHaveAttribute(
		'aria-pressed',
		'true'
	);
	await expect(page.locator('#review-name')).toHaveValue('Fan');
	const download = page.waitForEvent('download');
	await page.getByRole('button', { name: 'Download original 2' }).click();
	expect(readFileSync(await (await download).path())).toEqual(readFileSync(added));
});
