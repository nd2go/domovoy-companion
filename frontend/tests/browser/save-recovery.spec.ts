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

test('show the interrupted job and cancel it before deletion', async ({ page, api }) => {
	api.recoverable = true;
	const gate = api.gate();
	api.on('GET', '/api/llm/readiness', () =>
		json({
			ready: true,
			backend: 'codex_cli',
			profile_revision: 'control',
			timeout_seconds: 120,
			max_parallelism: 1,
		})
	);
	api.on('POST', '/api/tools/vision/detect', async (req) => {
		const headers = req.headers();
		api.jobs = [
			{
				job_id: headers['x-request-id'],
				photo_id: headers['x-companion-photo-id'],
				analysis_revision: Number(headers['x-companion-analysis-revision']),
				profile: 'control',
			},
		];
		await gate.promise;
		return json(detectedItems(['Bearing']));
	});
	const actions: string[] = [];
	api.on('POST', /\/jobs\/[^/]+\/[^/]+$/, (req) => {
		const action = req.url().split('/').pop()!;
		actions.push(action);
		return json({
			job_id: api.jobs[0].job_id,
			status: action === 'status' ? 'failed' : action === 'retry' ? 'queued' : 'cancelled',
			interrupted: action === 'status',
		});
	});
	api.on('DELETE', /\/drafts\/[^/]+$/, () => json({}));
	await selectLocation(page);
	await uploadPhoto(page);
	await page.getByRole('button', { name: /Analyze with AI/ }).click();
	await expect.poll(() => api.jobs.length).toBe(1);
	await page.goto('/location');
	gate.release();
	expect(api.jobs[0].photo_id).toBeTruthy();
	await page.getByRole('button', { name: 'Retry interrupted analysis' }).click();
	await expect(page.getByText(/Photo 1 · queued/)).toBeVisible();
	await expect(page.getByRole('button', { name: 'Delete draft' })).toBeDisabled();
	await page.getByRole('button', { name: 'Cancel analysis' }).click();
	await expect(page.getByText(/Photo 1 · cancelled/)).toBeVisible();
	page.once('dialog', (dialog) => dialog.accept());
	await page.getByRole('button', { name: 'Delete draft' }).click();
	await expect(page.getByRole('button', { name: 'Resume Session' })).toHaveCount(0);
	expect(actions).toEqual(['status', 'retry', 'cancel']);
});
