import { readFileSync } from 'node:fs';
import { readDrafts } from './helpers/recovery';
import { test, expect } from './fixtures/test';
import { fileURLToPath } from 'node:url';
import { selectLocation } from './helpers/scan';
import { json } from './fixtures/api';
import { config } from './fixtures/data';

const photo = fileURLToPath(
	new URL('../../../tests/assets/single_item_single_image.jpg', import.meta.url)
);
const invalidImageMessage =
	'Invalid or unsupported image. Choose a JPEG, PNG, WebP, GIF or HEIC/HEIF photo.';
const invalid = {
	name: 'not-an-image.jpg',
	mimeType: 'image/jpeg',
	buffer: Buffer.from('not an image'),
};

for (const suffix of ['', ' @mobile']) {
	test(`invalid primary and additional photos never enter capture and valid retry works${suffix}`, async ({
		page,
	}) => {
		await selectLocation(page);
		await page.locator('input[type="file"]').first().setInputFiles(invalid);
		await expect(
			page.getByRole('alert').getByText(invalidImageMessage, { exact: true })
		).toBeVisible();
		await page.getByRole('alert').getByRole('button', { name: 'Dismiss notification' }).click();
		await expect(page.getByRole('alert')).toHaveCount(0);
		await expect(page.getByAltText('Captured 1', { exact: true })).toHaveCount(0);
		await expect(page.getByRole('button', { name: 'Analyze with AI' })).toBeDisabled();
		await page.locator('input[type="file"]').first().setInputFiles(photo);
		await expect(page.getByAltText('Captured 1', { exact: true })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Analyze with AI' })).toBeEnabled();
		await page.getByRole('button', { name: 'Expand options' }).click();
		const additional = page.locator('input[type="file"]').first();
		await additional.setInputFiles(invalid);
		await expect(page.getByText('Image Count: 1', { exact: true })).toBeVisible();
		await expect(
			page.getByRole('alert').getByText(invalidImageMessage, { exact: true })
		).toBeVisible();
		await additional.setInputFiles(photo);
		await expect(page.getByText('Image Count: 2', { exact: true })).toBeVisible();
	});
}

test('a late decode cannot add a photo to a removed item', async ({ page }) => {
	await selectLocation(page);
	await page.locator('input[type="file"]').first().setInputFiles(photo);
	await expect(page.getByAltText('Captured 1', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.evaluate(() => {
		const original = window.createImageBitmap.bind(window);
		let release!: () => void;
		const gate = new Promise<void>((resolve) => (release = resolve));
		Object.assign(window, { releaseImageValidation: release });
		window.createImageBitmap = (async (...args: Parameters<typeof createImageBitmap>) => {
			Object.assign(window, { imageValidationStarted: true });
			await gate;
			const bitmap = await original(...args);
			Object.assign(window, { imageValidationFinished: true });
			return bitmap;
		}) as typeof createImageBitmap;
	});
	await page.locator('input[type="file"]').first().setInputFiles(photo);
	await expect
		.poll(() =>
			page.evaluate(
				() => (window as unknown as { imageValidationStarted?: boolean }).imageValidationStarted
			)
		)
		.toBe(true);
	await page.getByRole('button', { name: 'Remove image', exact: true }).click();
	await page.evaluate(() =>
		(window as unknown as { releaseImageValidation: () => void }).releaseImageValidation()
	);
	await expect
		.poll(() =>
			page.evaluate(
				() => (window as unknown as { imageValidationFinished?: boolean }).imageValidationFinished
			)
		)
		.toBe(true);
	await expect(page.getByAltText('Captured 1', { exact: true })).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Analyze with AI' })).toBeDisabled();
});

test('reject an oversized batch and accept a retry at the total image limit', async ({
	page,
	api,
}) => {
	api.on('GET', '/api/config', () => json({ ...config(), capture_max_images: 30 }));
	await selectLocation(page);
	const tiny = {
		name: 'tiny.png',
		mimeType: 'image/png',
		buffer: Buffer.from(
			'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC',
			'base64'
		),
	};
	await page.locator('input[type="file"]').first().setInputFiles(tiny);
	await expect(page.getByAltText('Captured 1', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page
		.locator('input[type="file"]')
		.first()
		.setInputFiles(Array.from({ length: 30 }, () => tiny));
	await expect(page.getByText('Image Count: 1', { exact: true })).toBeVisible();
	await expect(
		page.getByRole('alert').getByText('Maximum 30 images allowed', { exact: true })
	).toBeVisible();
	await page
		.locator('input[type="file"]')
		.first()
		.setInputFiles(Array.from({ length: 29 }, () => tiny));
	await expect(page.getByText('Image Count: 30', { exact: true })).toBeVisible();
	await page.getByRole('alert').getByRole('button', { name: 'Dismiss notification' }).click();
	await expect(page.getByRole('alert')).toHaveCount(0);
	await page.locator('input[type="file"]').nth(-2).setInputFiles(tiny);
	await expect(
		page.getByRole('alert').getByText('Maximum 30 images allowed', { exact: true })
	).toBeVisible();
	await expect(page.getByAltText('Captured 2', { exact: true })).toHaveCount(0);
});

const views = ['overview.jpg', 'plate.jpg', 'serial.jpg'].map((name) => ({
	name,
	mimeType: 'image/jpeg',
	buffer: readFileSync(photo),
}));

for (const suffix of ['', ' @mobile']) {
	for (const grouped of [true, false]) {
		const choice = grouped ? 'One item with 3 photos' : '3 separate items';
		test(`capture keeps the selected order after reload for ${choice}${suffix}`, async ({
			page,
			api,
		}) => {
			await selectLocation(page);
			const upload = page.locator('input[type="file"]').first();
			const dialog = page.getByRole('dialog', { name: 'How should these 3 photos be added?' });
			const queue = page.getByAltText(/^Captured [0-9]+$/);
			await upload.setInputFiles(views);
			await expect(dialog).toBeVisible();
			if (suffix) await dialog.getByRole('button', { name: 'Cancel' }).tap();
			else await page.keyboard.press('Escape');
			await expect(dialog).toHaveCount(0);
			await expect(queue).toHaveCount(0);
			expect(
				api.requests.filter(
					(r) => /\/api\/(drafts|tools\/vision\/detect)/.test(r.url()) && r.method() !== 'GET'
				)
			).toHaveLength(0);
			await upload.setInputFiles(views);
			const action = dialog.getByRole('button', { name: choice });
			await expect(action).toBeInViewport();
			if (suffix) await action.tap();
			else await action.press('Enter');
			const count = grouped ? 1 : 3;
			await expect(queue).toHaveCount(count);
			const expected = grouped
				? [{ filename: views[0].name, additionalFilenames: views.slice(1).map((v) => v.name) }]
				: views.map((v) => ({ filename: v.name }));
			await expect
				.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.images)
				.toMatchObject(expected);
			await page.reload();
			await page.getByRole('button', { name: 'Resume Session' }).click();
			await expect(queue).toHaveCount(count);
			await expect(
				page.getByText(grouped ? 'Image Count: 3' : 'Image Count: 1', { exact: true })
			).toHaveCount(count);
			expect(api.requests.filter((r) => r.url().includes('/api/tools/vision/detect'))).toHaveLength(
				0
			);
			expect(
				api.requests.filter((r) => r.method() === 'PUT' && r.url().includes('/photos/'))
			).toHaveLength(3);
		});
	}
}

test('invalid file in a selection leaves the queue empty and permits a retry', async ({ page }) => {
	await selectLocation(page);
	const upload = page.locator('input[type="file"]').first();
	await upload.setInputFiles([views[0], invalid, views[2]]);
	await expect(
		page.getByRole('alert').getByText(invalidImageMessage, { exact: true })
	).toBeVisible();
	await expect(page.getByRole('dialog')).toHaveCount(0);
	await expect(page.getByAltText('Captured 1')).toHaveCount(0);
	await upload.setInputFiles(views);
	await page.getByRole('button', { name: 'One item with 3 photos' }).click();
	await expect(page.getByText('Image Count: 3', { exact: true })).toBeVisible();
});

test('a second resume keeps photos added to a restored group and separate items', async ({
	page,
	api,
}) => {
	await selectLocation(page);
	const upload = page.locator('input[type="file"]').nth(-2);
	const resume = async () => {
		await page.reload();
		await page.getByRole('button', { name: 'Resume Session' }).click();
		await expect(page.getByAltText('Captured 1', { exact: true })).toBeVisible();
	};
	const originals = () =>
		api.requests
			.filter((r) => r.method() === 'PUT' && r.url().includes('/photos/'))
			.map((r) => r.url());
	await upload.setInputFiles(views.slice(0, 2));
	await page.getByRole('button', { name: 'One item with 2 photos' }).click();
	await expect
		.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.images)
		.toHaveLength(1);
	await resume();
	expect(originals()).toHaveLength(2);
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.locator('input[type="file"]').first().setInputFiles(views[2]);
	await expect(page.getByText('Image Count: 3')).toBeVisible();
	await upload.setInputFiles(views);
	await page.getByRole('button', { name: '3 separate items' }).click();
	await expect
		.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.images)
		.toHaveLength(4);
	await resume();
	await expect(page.getByText('Image Count: 1', { exact: true })).toHaveCount(3);
	await expect(page.getByText('Image Count: 3', { exact: true })).toHaveCount(1);
	expect(originals()).toHaveLength(6);
	expect(new Set(originals()).size).toBe(6);
	await resume();
	await expect(page.getByAltText(/^Captured [0-9]+$/)).toHaveCount(4);
	expect(originals()).toHaveLength(6);
});

test('a newer server revision blocks the upload of pending photos from an older tab', async ({
	page,
	api,
}) => {
	await selectLocation(page);
	const upload = page.locator('input[type="file"]').nth(-2);
	await upload.setInputFiles(views[0]);
	await expect
		.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.images)
		.toHaveLength(1);
	const saved = page.waitForResponse(
		(r) => r.request().method() === 'PATCH' && r.url().includes('/api/drafts/')
	);
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	const draft = await (await saved).json();
	await expect(page.getByAltText('Captured 1')).toBeVisible();
	await upload.setInputFiles(views.slice(1));
	await page.getByRole('button', { name: 'One item with 2 photos' }).click();
	await expect
		.poll(async () => (await readDrafts(page, 'deployment:user:g1'))[0]?.pendingCaptureRevision)
		.toEqual(expect.any(Number));
	api.on('GET', '/api/drafts', () => json([{ ...draft, revision: draft.revision + 10 }]));
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByText('Image Count: 1', { exact: true })).toBeVisible();
	await expect(page.getByAltText('Captured 2')).toHaveCount(0);
	expect(
		api.requests.filter((r) => r.method() === 'PUT' && r.url().includes('/photos/'))
	).toHaveLength(1);
});
