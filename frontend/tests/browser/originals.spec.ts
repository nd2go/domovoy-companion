import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import { analyzePhotos, confirmItems, selectLocation, submitItems } from './helpers/scan';
import { readDrafts } from './helpers/recovery';

const asset = (name: string) =>
	fileURLToPath(new URL('../../../tests/assets/' + name, import.meta.url));
const label = asset('size-label.heic');
const overview = asset('single_item_single_image.jpg');
const detail = asset('single_item_multi_image_2.jpg');

test('HEIC and JPEG originals survive recovery, preview edits and confirmation', async ({
	page,
	api,
}) => {
	api.recoverable = true;
	let sent: unknown;
	api.on('POST', '/api/tools/vision/detect', (request) => {
		expect(request.postDataBuffer()?.includes(readFileSync(label))).toBe(true);
		return json(detectedItems(['Shoes']));
	});
	api.on('POST', /\/drafts\/[^/]+\/save$/, (request) => {
		const body = request.postDataJSON();
		sent = body.photos;
		return json({ ...body, complete: true, rows: [{ status: 'saved', entity_id: 'shoes' }] });
	});
	await selectLocation(page);
	await page.locator('input[type="file"]').first().setInputFiles([label, overview, detail]);
	await page.getByRole('button', { name: 'One item with 3 photos' }).click();
	await expect
		.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.images)
		.toMatchObject([{ filename: 'size-label.heic', mimeType: 'image/heic' }]);
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByAltText('Captured 1')).toBeVisible();
	await analyzePhotos(page);
	const uploads = api.requests.filter((r) => r.method() === 'PUT' && r.url().includes('/photos/'));
	expect(uploads).toHaveLength(3);
	const selections = uploads.map((request, index) => {
		expect(request.postDataBuffer()?.includes(readFileSync([label, overview, detail][index]))).toBe(
			true
		);
		return { photo_id: request.url().split('/').at(-1) };
	});
	await page.getByRole('button', { name: /Attached Photos/ }).click();
	const downloaded = page.waitForEvent('download');
	await page.getByRole('button', { name: 'Download original 1' }).click();
	const file = await downloaded;
	expect(file.suggestedFilename()).toBe('size-label.heic');
	expect(readFileSync(await file.path())).toEqual(readFileSync(label));
	await page.getByRole('button', { name: 'Edit thumbnail image', exact: true }).click();
	await page.getByRole('button', { name: 'Rotate 90° right', exact: true }).click();
	await page.getByRole('button', { name: 'Save Thumbnail', exact: true }).click();
	await confirmItems(page, 1);
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	expect(sent).toEqual([selections]);
});
