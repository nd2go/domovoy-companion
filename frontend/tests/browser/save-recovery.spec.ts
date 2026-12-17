import { test, expect } from './fixtures/test';
import { json, type MockApi } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import {
	analyzePhotos,
	selectLocation,
	uploadPhoto,
	confirmItems,
	submitItems,
} from './helpers/scan';
import type { Page } from '@playwright/test';

async function summary(page: Page, api: MockApi) {
	api.recoverable = true;
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Bearing'])));
	await selectLocation(page);
	await uploadPhoto(page);
	await analyzePhotos(page);
	await confirmItems(page, 1);
}

test('resume an incomplete photo on the same saved item', async ({ page, api }) => {
	const requests: unknown[] = [];
	const receipt = {
		rows: [
			{
				status: 'incomplete',
				entity_id: 'item-a',
				photos: [{ photo_id: 'p', status: 'rejected' }],
			},
		],
		complete: false,
	};
	api.on('POST', /\/drafts\/[^/]+\/save$/, (req) => {
		const body = req.postDataJSON();
		requests.push(body);
		if (requests.length === 1) {
			api.confirmedDraft = true;
			Object.assign(receipt, body);
			return json(receipt);
		}
		return json({ ...receipt, rows: [{ status: 'saved', entity_id: 'item-a' }], complete: true });
	});
	api.on('GET', /\/drafts\/[^/]+\/save$/, () => json(receipt));
	await summary(page, api);
	await submitItems(page);
	await expect(page.getByText('Homebox ID item-a')).toBeVisible();
	await expect(page.getByText('Photo 1 · rejected')).toBeVisible();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByText('Homebox ID item-a')).toBeVisible();
	await expect(page.getByRole('button', { name: /Submit All Items/ })).toHaveCount(0);
	await page.getByRole('button', { name: 'Continue save' }).click();
	await expect(page).toHaveURL(/\/success$/);
	expect(requests).toHaveLength(2);
	expect(requests[0]).toEqual(requests[1]);
	expect(requests[0]).toMatchObject({
		items: [{ name: 'Bearing' }],
		photos: [[{ photo_id: expect.any(String) }]],
	});
});

test('an uncertain creation needs an explicit match', async ({ page, api }) => {
	const decisions: unknown[] = [];
	let writes = 0;
	api.on('POST', /\/drafts\/[^/]+\/save$/, (req) => {
		writes++;
		return json({
			...req.postDataJSON(),
			complete: false,
			rows: [{ status: 'uncertain', attempt: 'attempt-1' }],
		});
	});
	api.on('GET', /\/save\/0\/candidates$/, () =>
		json([{ id: 'original', name: 'Bearing', quantity: 1, fingerprint: 'fingerprint' }])
	);
	api.on('POST', /\/save\/0\/resolve$/, (req) => {
		decisions.push(req.postDataJSON());
		return json({
			...req.postDataJSON(),
			items: [{ name: 'Bearing' }],
			complete: true,
			rows: [{ status: 'saved', entity_id: 'original' }],
		});
	});
	await summary(page, api);
	await submitItems(page);
	await page.getByRole('button', { name: 'Check Homebox' }).click();
	await expect(page.getByText(/Bearing ×1/)).toBeVisible();
	expect(decisions).toEqual([]);
	await page.getByRole('button', { name: 'Link this item' }).click();
	await expect(page).toHaveURL(/\/success$/);
	expect(decisions).toMatchObject([
		{ action: 'link', entity_id: 'original', fingerprint: 'fingerprint', attempt: 'attempt-1' },
	]);
	expect(writes).toBe(1);
});

test('a completed receipt opens without another create or upload', async ({ page, api }) => {
	let writes = 0;
	let receipt: unknown;
	api.on('POST', /\/drafts\/[^/]+\/save$/, (req) => {
		writes++;
		api.confirmedDraft = true;
		receipt = {
			...req.postDataJSON(),
			rows: [{ status: 'saved', entity_id: 'item-b' }],
			complete: true,
		};
		return json({ status: 'confirming', complete: false }, 202);
	});
	api.on('GET', /\/drafts\/[^/]+\/save$/, () => json(receipt));
	await summary(page, api);
	await submitItems(page);
	await expect(page.getByRole('button', { name: 'Continue save' })).toBeEnabled();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByText('Homebox ID item-b')).toBeVisible();
	await expect(page.getByText('All items and photos are saved.')).toBeVisible();
	await expect(page.getByText(/ready to submit|will be uploaded/)).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Edit item' })).toHaveCount(0);
	await page.getByRole('button', { name: 'View saved items' }).click();
	await expect(page).toHaveURL(/\/success$/);
	expect(writes).toBe(1);
});
