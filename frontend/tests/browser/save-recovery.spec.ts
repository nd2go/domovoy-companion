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

async function interruptScan(page: Page, api: MockApi) {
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
	await selectLocation(page);
	await uploadPhoto(page);
	await page.getByRole('button', { name: /Analyze with AI/ }).click();
	await expect.poll(() => api.jobs.length).toBe(1);
	await page.goto('/location');
	gate.release();
	expect(api.jobs[0].photo_id).toBeTruthy();
}

test('@mobile reopen a finished job twice and read the same result', async ({ page, api }) => {
	api.on('POST', /\/jobs\/[^/]+\/status$/, () =>
		json({ job_id: api.jobs[0].job_id, status: 'succeeded', interrupted: false })
	);
	await interruptScan(page, api);
	const original = api.jobs[0];
	for (let i = 0; i < 2; i++) {
		if (i) await page.reload();
		await expect(page.getByText('Photo 1 · succeeded')).toBeVisible();
		await page.getByRole('button', { name: 'Resume Session' }).tap();
		await expect(page.getByRole('button', { name: 'Resume analysis' })).toBeVisible();
	}
	await page.getByRole('button', { name: 'Resume analysis' }).tap();
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Bearing');
	expect(api.jobs[0]).toEqual(original);
	const requests = api.requests.filter((req) => req.url().endsWith('/tools/vision/detect'));
	expect(requests).toHaveLength(2);
	expect(requests[1].headers()['x-request-id']).toBe(original.job_id);
});

test('show the interrupted job and cancel it before deletion', async ({ page, api }) => {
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
	await interruptScan(page, api);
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

test('changing photo options discards the old analysis revision', async ({ page, api }) => {
	api.on('POST', /\/jobs\/[^/]+\/status$/, () =>
		json({ job_id: api.jobs[0].job_id, status: 'succeeded', interrupted: false })
	);
	await interruptScan(page, api);
	const original = api.jobs[0];
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByRole('button', { name: 'Resume analysis' })).toBeVisible();
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.getByText('Separate into multiple items').click();
	await analyzePhotos(page);
	expect(api.jobs[0].job_id).not.toEqual(original.job_id);
	expect(api.jobs[0].analysis_revision).toBe(Number(original.analysis_revision) + 1);
});

test('read a running job before checking the single CLI slot', async ({ page, api }) => {
	let ready = false;
	let polls = 0;
	api.on('POST', /\/jobs\/[^/]+\/status$/, () => {
		polls++;
		return json({
			job_id: api.jobs[0].job_id,
			status: ready ? 'succeeded' : 'running',
			interrupted: false,
		});
	});
	await interruptScan(page, api);
	const original = api.jobs[0];
	await expect(page.getByText('Photo 1 · running')).toBeVisible();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	const count = () => api.requests.filter((req) => req.url().endsWith('/llm/readiness')).length;
	const initial = count();
	await page.getByRole('button', { name: 'Resume analysis' }).click();
	await expect.poll(() => polls).toBeGreaterThan(1);
	expect(count()).toBe(initial);
	ready = true;
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Bearing');
	expect(api.jobs[0]).toEqual(original);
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
